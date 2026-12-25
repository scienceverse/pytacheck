"""The tasks a paper names (port of metacheck's test-task-paper.R, and faults of it that are fixed).

The parts of test-task-paper.R about the RO-Crate belong to the tests of the crate.
"""

from __future__ import annotations

import time
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.datacheck import task_paper
from metacheck.datacheck._task_names import _task_standard_names
from metacheck.datacheck.task_paper import _task_paper_main, _task_paper_match, _task_paper_tasks

FIXTURES = Path("upstream/metacheck/tests/testthat/fixtures")


def named(*sentences: str) -> dict[str, int]:
    """The tasks of a paper with these sentences, and in how many of them each is."""
    found = _task_paper_tasks(pc.test_paper(list(sentences)))
    assert found is not None
    return dict(zip(found["name"].tolist(), found["n"].tolist(), strict=True))


def paper_tasks(names: list[str], n: list[int], listed: list[bool] | None = None) -> pd.DataFrame:
    listed = [True] * len(names) if listed is None else listed
    return pd.DataFrame({"name": names, "n": n, "listed": listed, "i": range(1, len(names) + 1)})


def test_the_tasks_a_paper_names_are_found_in_its_sentences() -> None:
    assert _task_paper_tasks(None) is None
    paper = pc.test_paper(
        [
            "Participants completed a visual search task.",
            "In the visual search task, the target was a red circle.",
            "Accuracy in the Visual Search Task was high.",
            "They also did the heart rate discrimination task.",
            "The heart-rate discrimination task had 40 trials.",
            "Vigilance was high throughout the task.",
            "The same task was used in each block.",
            "Each participant's task was to respond quickly.",
            "Task load was rated on the NASA Task Load Index.",
            "They filled in the Edinburgh Handedness Inventory.",
        ]
    )
    found = _task_paper_tasks(paper)
    assert found is not None
    # a name of the dictionary, in three sentences
    assert found.iloc[0][["name", "n", "listed"]].tolist() == ["visual search task", 3, True]
    # the paper's own name for a task that the dictionary does not list
    own = found.loc[~found["listed"], "name"].tolist()
    assert {"heart rate discrimination task", "heart-rate discrimination task"} & set(own)
    # an ordinary word of the dictionary without "task" after it, a questionnaire, and phrases that
    # name no task
    no_task = "vigilance|inventory|same|participant|nasa|load"
    assert not found["name"].str.lower().str.contains(no_task).any()


def test_the_reference_list_is_left_out() -> None:
    paper = pc.test_paper(["Smith (2020). The Stroop task. Journal of Tasks."] * 4)
    paper.section = paper.section.assign(header="References")
    assert _task_paper_tasks(paper) is None


def test_an_abbreviation_counts_for_the_name_it_is_the_initials_of() -> None:
    found = named(
        "We used an inattentional blindness task.",
        "The IB task had one critical trial.",
        "In the IB task, a cross appeared.",
        "Performance in the IB task was scored.",
    )
    assert next(iter(found.items())) == ("inattentional blindness task", 4)
    assert "ib task" not in found
    # a sentence with the name and its abbreviation is one sentence
    found = named("We used an inattentional blindness task (the IB task).", "The IB task was hard.")
    assert found == {"inattentional blindness task": 2}


def test_each_task_of_a_sentence_has_its_own_name() -> None:
    found = named("Metabites task and lexicality task were done online.")
    assert found == {"lexicality task": 1, "metabites task": 1}


def test_task_and_paradigm_together() -> None:
    found = named(
        "The metabites task paradigm was new.",
        "The metabites paradigm task had 40 trials.",
        "Every metabites paradigm was scored.",
    )
    assert found == {"metabites task": 3}


def test_a_name_starts_at_the_start_of_a_word() -> None:
    assert named("The Müller-Lyer task had 40 trials.") == {"müller-lyer task": 1}


def test_a_phrase_without_words_of_its_own_names_no_task() -> None:
    assert named("This game paradigm was new.", "Every procedure task was scored.") == {}


def test_words_of_another_phrase_are_no_name() -> None:
    # "Encoding task" is in the dictionary; "encoding and test" are two phases
    assert named("Between encoding and test, participants rested.") == {}
    assert "Stroop task" in named("The Stroop colour task had 40 trials.")


def test_names_with_the_same_words_are_one_task() -> None:
    # the dictionary has "false belief task" and "False Belief task", "Naming tasks" and two
    # "naming (...)"
    assert named("A false belief task was last.") == {"false belief task": 1}
    assert named("The naming task took 10 min.") == {"Naming tasks": 1}
    # it has only the "reading (covert)" and the "reading (overt)"
    assert named("The reading task followed.") == {"reading task": 1}


def test_the_one_task_of_a_paper_is_the_name_that_clearly_leads() -> None:
    assert _task_paper_main(None) is None

    def main(n: list[int], **limits: float) -> str | None:
        names = ["Stroop task", "color-word stroop task", "digit span task"]
        found = _task_paper_main(paper_tasks(names, n), **limits)
        return None if found is None else found["name"]

    # at least three sentences
    assert main([2, 1, 1]) is None
    # twice as many as any other task; a variant of the name is no other task
    assert main([6, 5, 3]) == "Stroop task"
    assert main([6, 5, 4]) is None
    assert main([6, 5, 4], ratio=1.5) == "Stroop task"
    assert main([6, 5, 3], min_n=7) is None


def test_a_task_without_a_name_gets_the_one_task_the_paper_names() -> None:
    stroop = pc.test_paper(
        [
            "Participants did a Stroop task.",
            "The Stroop task had 96 trials.",
            "Response times in the Stroop task were analysed.",
            "A digit span task followed.",
        ]
    )

    def unnamed() -> list[dict]:
        return [{"name": "exp1", "files": ["data/s1.csv"]}, {"files": ["data/t.csv"]}]

    got = _task_standard_names(unnamed(), stroop)
    assert [t["standard_name"] for t in got] == ["Stroop task", "Stroop task"]
    assert got[0]["standard_name_confidence"] == "low"
    assert got[0]["name_in_paper"] == "Stroop task"
    # a name from the files stays, with its own confidence
    mixed = _task_standard_names(
        [{"name": "gonogo", "files": ["a/g.csv"]}, {"name": "exp1", "files": ["a/s.csv"]}], stroop
    )
    assert mixed[0]["standard_name"] == "go/no-go task"
    assert mixed[0]["standard_name_confidence"] == "medium"
    assert mixed[0].get("name_in_paper") is None
    assert mixed[1]["standard_name"] == "Stroop task"
    # not when another task of the study has that name from its files
    other = _task_standard_names(
        [{"name": "stroop", "files": ["a/s.csv"]}, {"name": "exp1", "files": ["a/o.csv"]}], stroop
    )
    assert other[0]["standard_name_confidence"] == "high"
    assert other[1].get("standard_name") is None
    assert other[1].get("name_in_paper") is None
    # the paper's own name is no standard name
    got = _task_standard_names(
        unnamed(), pc.test_paper(["The metabites task was done online."] * 3)
    )
    assert got[0].get("standard_name") is None
    assert got[0]["name_in_paper"] == "metabites task"
    # no paper, or a paper that names no task often enough: as before
    assert _task_standard_names(unnamed())[0].get("name_in_paper") is None
    once = _task_standard_names(unnamed(), pc.test_paper("A Stroop task was used."))
    assert once[0].get("standard_name") is None


FOUND = paper_tasks(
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


@pytest.mark.parametrize(
    ("name", "file", "task"),
    [
        # every word of the name, the words written together, and the initials
        ("corsi_task", "data/all.csv", "corsi task"),
        (None, "data/Corsi01.csv", "corsi task"),
        ("visualsearch_p1", "data/all.csv", "visual search task"),
        ("VisualSearch", "data/all.csv", "visual search task"),
        ("ds_testblock", "data/all.csv", "digit span task"),
        ("MBRT_testblock_sequence", "data/all.csv", "mental body rotation task"),
        # the names of the folders count too
        ("exp1", "raw/digit_span/s1.csv", "digit span task"),
        # no name fits; a part of a word is no word; an own name in one sentence
        ("exp1", "data/s1.csv", None),
        ("searching", "data/s1.csv", None),
        ("oddity", "data/s1.csv", None),
        # the usual short words for a participant and a response time are no initials
        ("data_RT", "data/data_RT.csv", None),
        ("vp", "raw/vp01.csv", None),
    ],
)
def test_a_task_is_matched_to_the_task_its_files_are_named_after(
    name: str | None, file: str, task: str | None
) -> None:
    at = _task_paper_match(name, [file], FOUND)
    assert (None if at is None else FOUND["name"][at]) == task


def test_match_limits() -> None:
    at = _task_paper_match("oddity", ["data/s1.csv"], FOUND, min_n=1)
    assert at is not None and FOUND["name"][at] == "oddity task"
    assert _task_paper_match("corsi", ["data/s1.csv"], None) is None


def test_the_tasks_of_a_study_with_several_are_told_apart() -> None:
    paper = pc.test_paper(
        [
            "Participants did a Corsi task and a digit span task.",
            "The Corsi task had 20 trials.",
            "In the Corsi task, blocks lit up.",
            "The digit span task had 14 trials.",
            "Digits in the digit span task were spoken.",
        ]
    )
    names = {"corsi_block": "d/a.csv", "ds": "d/b.csv", "exp": "d/c.csv"}
    got = _task_standard_names([{"name": n, "files": [f]} for n, f in names.items()], paper)
    assert got[0]["standard_name"] == "Corsi Blocks"  # from the files, as before
    assert got[1]["standard_name"] == "digit span task"
    assert got[1]["standard_name_confidence"] == "medium"
    assert got[1]["name_in_paper"] == "digit span task"
    assert got[2].get("name_in_paper") is None  # the paper has no one task


def test_a_paper_of_real_length_is_read_quickly() -> None:
    paper = pc.read(FIXTURES / "psychsci" / "0956797614527830.json")
    assert isinstance(paper, pc.Paper)
    task_paper._task_paper_tasks(paper)  # (reads the dictionary and compiles its patterns)
    start = time.perf_counter()
    found = task_paper._task_paper_tasks(paper)
    assert found is not None
    assert time.perf_counter() - start < 1


def test_long_sentences_take_linear_time() -> None:
    def seconds(n: int) -> float:
        paper = pc.test_paper(["the stroop and " * n + "task", "a-b'" * n + " task " * n])
        return min(timed(paper) for _ in range(3))

    def timed(paper: pc.Paper) -> float:
        start = time.perf_counter()
        _task_paper_tasks(paper)
        return time.perf_counter() - start

    seconds(100)
    assert seconds(16_000) < 12 * max(seconds(4_000), 0.005)
