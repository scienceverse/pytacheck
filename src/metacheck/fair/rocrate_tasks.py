"""The experimental tasks in an RO-Crate (port of the task functions of ``R/rocrate.R``).

Each task found in the trial-level files of a repository
(:func:`metacheck.datacheck._task_grouping._repo_metadata_tasks`) is an entity of type
``metacheck:Task``; the tasks the paper names are listed at the top of the crate.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck.fair.rocrate import _repo_metadata_id, _repo_metadata_id_one, _rocrate_ref

__all__: list[str] = []


def _rocrate_paper_tasks(
    paper_tasks: pd.DataFrame | None, min_n: int = 2, max: int = 20
) -> list[dict[str, Any]] | None:
    """The tasks a paper names (``_task_paper_tasks()``), as listed for the whole deposit.

    Port of ``R/rocrate.R::.rocrate_paper_tasks()``: each name of the dictionary of tasks, and
    each of the paper's own names that is in at least *min_n* sentences; at most *max*, the most
    named first. ``None`` when there are none.
    """
    from metacheck.datacheck.tasks import tasks
    from metacheck.fair.metadata import _compact, _RList

    if paper_tasks is None:
        return None
    keep = paper_tasks[paper_tasks["listed"] | (paper_tasks["n"] >= min_n)].head(max)
    if keep.empty:
        return None
    pages = tasks()["url"].tolist()
    return _RList(
        _compact(
            {
                "name": t["name"],
                "metacheck:inTaskList": bool(t["listed"]),
                "sameAs": (pages[t["i"] - 1] or None) if t["listed"] else None,
                "metacheck:sentences": int(t["n"]),
            }
        )
        for t in keep.to_dict("records")
    )


def _stat(
    x: Mapping[str, Any] | None, more: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """A mean with its standard deviation and number of values, and what else is said of it."""
    from metacheck.fair.metadata import _compact

    if not x:
        return None
    return _compact({"mean": x.get("mean"), "sd": x.get("sd"), "n": x.get("n"), **(more or {})})


def _reliability(x: Mapping[str, Any] | None) -> dict[str, Any] | None:
    """The split-half reliability of a task's measures, and of the difference between its two
    conditions."""
    from metacheck.fair.metadata import _compact

    if not x:
        return None

    def half(measure: str) -> dict[str, Any] | None:
        found = x.get(measure)
        return {"coefficient": found.get("coefficient"), "n": found.get("n")} if found else None

    difference = None
    if diff := x.get("condition_difference"):
        coefficient = diff.get("coefficient")
        difference = _compact(
            {
                "name": diff.get("contrast"),
                "metacheck:responseTime": _stat(diff.get("response_time")),
                "coefficient": coefficient,
                "n": diff.get("n") if coefficient is not None else None,
            }
        )
    return _compact(
        {
            "metacheck:method": x.get("method"),
            "metacheck:responseTime": half("response_time"),
            "metacheck:accuracy": half("accuracy"),
            "metacheck:conditionDifference": difference,
        }
    )


def _summary_column(s: Mapping[str, Any], file_ids: set[str]) -> dict[str, Any]:
    """A column of another table that holds the participants' averages of a task."""
    from metacheck.fair.metadata import _compact, _RList

    sid = _repo_metadata_id_one(s["file"])
    return _compact(
        {
            "metacheck:sourceFile": {"@id": sid} if sid in file_ids else s["file"],
            "name": s.get("column"),
            "metacheck:rowFilter": s.get("row_filter"),
            "metacheck:participantVariable": s.get("participant_column"),
            "metacheck:measure": s.get("measure"),
            "metacheck:statistic": s.get("statistic"),
            "metacheck:trials": s.get("trials"),
            "metacheck:condition": s.get("condition"),
            "metacheck:conditionDifference": s.get("difference"),
            "metacheck:form": s.get("form"),
            "metacheck:trialExclusion": s.get("exclusion"),
            "metacheck:exclusionInCode": _RList(s["code"]) if s.get("code") else None,
            "metacheck:agreement": s.get("agreement"),
            "metacheck:numberOfParticipants": s.get("participants"),
            "metacheck:correlation": s.get("correlation"),
        }
    )


def _rocrate_tasks(
    tasks: Sequence[Mapping[str, Any]], file_ids: Sequence[str]
) -> tuple[list[dict[str, Any]], dict[str, list[str]]]:
    """The entities of the experimental *tasks*, and the ids of the tasks of each file.

    Port of ``R/rocrate.R::.rocrate_tasks()``. *file_ids* are the ids of the crate's files: only
    those are linked to.
    """
    from metacheck.fair.metadata import _compact, _RList

    known = set(file_ids)
    entities: list[dict[str, Any]] = []
    by_file: dict[str, list[str]] = {}

    def linked(paths: Sequence[str]) -> list[str]:
        return [i for i in dict.fromkeys(_repo_metadata_id(paths)) if i in known]

    for k, t in enumerate(tasks, start=1):
        task_id = f"#task-{k}"
        source = linked(t["files"])
        for f in source:
            by_file.setdefault(f, []).append(task_id)
        versions = linked(t.get("versions") or [])
        program = linked([t["program"]]) if t.get("program") else []
        rt = t.get("response_time") or {}
        accuracy = t.get("accuracy") or {}
        quality = t.get("quality") or {}
        entity = {
            "@id": task_id,
            "@type": "metacheck:Task",
            "name": t.get("name"),
            "metacheck:nameSource": t.get("name_source"),
            # the task's name in the dictionary of tasks, with its page there
            "metacheck:standardName": t.get("standard_name"),
            "metacheck:nameConfidence": t.get("standard_name_confidence"),
            "sameAs": t.get("standard_name_url"),
            # the one task the paper names, for a task whose files give no name
            "metacheck:nameInPaper": t.get("name_in_paper"),
            "metacheck:software": t.get("software"),
            # the program that wrote the task's files, when it is among the crate's files
            "metacheck:program": {"@id": program[0]} if program else None,
            "metacheck:sourceFiles": _rocrate_ref(source) if source else None,
            "metacheck:numberOfFiles": len(t["files"]),
            # the files with the same trials in another version (a processed table, a table after
            # exclusions), which the task is not described from
            "metacheck:versionFiles": _rocrate_ref(versions) if versions else None,
            # the phases of the task that a column of its files names (learning, test)
            "metacheck:phases": _RList(t["phases"]) if t.get("phases") else None,
            # (only when a task was described from a part of its files)
            "metacheck:numberOfFilesRead": t.get("files_read"),
            "metacheck:numberOfParticipants": t.get("participants"),
            "metacheck:participantVariable": t.get("participant_column"),
            "metacheck:trialsPerParticipant": t.get("trials"),
            "metacheck:practiceTrialsPerParticipant": t.get("practice_trials"),
            "metacheck:numberOfBlocks": t.get("blocks"),
            "metacheck:numberOfStimuli": t.get("stimuli"),
            "metacheck:numberOfResponseOptions": t.get("response_options"),
            "metacheck:responseTimeVariable": t.get("response_time_column"),
            "metacheck:accuracyVariable": t.get("accuracy_column"),
            "metacheck:conditionVariable": t.get("condition_column"),
            "metacheck:conditions": _RList(
                _compact(
                    {
                        "name": c.get("name"),
                        "metacheck:trialsPerParticipant": c.get("trials_per_participant"),
                        "metacheck:responseTime": _stat(c.get("response_time")),
                        "metacheck:accuracy": _stat(c.get("accuracy")),
                    }
                )
                for c in t["conditions"]
            )
            if t.get("conditions")
            else None,
            "metacheck:responseTime": _stat(
                rt,
                {
                    "unit": rt.get("unit"),
                    "metacheck:recordedUnit": rt.get("recorded_unit"),
                    "metacheck:trials": rt.get("trials"),
                },
            ),
            "metacheck:accuracy": _stat(
                accuracy,
                {
                    "metacheck:chance": accuracy.get("chance"),
                    "metacheck:nearChance": accuracy.get("near_chance"),
                },
            ),
            "metacheck:reliability": _reliability(t.get("reliability")),
            "metacheck:trialsWithoutResponse": quality.get("no_response"),
            "metacheck:responsesFasterThan200ms": quality.get("faster_than_200_ms"),
            # the columns of the deposit's other tables that hold the participants' averages of
            # this task
            "metacheck:summaryColumns": _RList(_summary_column(s, known) for s in t["summaries"])
            if t.get("summaries")
            else None,
        }
        entities.append(_compact(entity))
    return entities, by_file
