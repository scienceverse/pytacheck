"""How the files of a repository are put together into tasks (R: test-task-grouping.R)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from metacheck.datacheck._task_grouping import _TASK_NOT_DATA_RE, _repo_metadata_tasks
from metacheck.datacheck._task_names import (
    _TASK_FOLDER_NOT_NAME_RE,
    _task_file_family,
    _task_name_from_files,
    _task_names_from_folders,
    _task_own_stem,
)
from metacheck.datacheck._task_roles import _matches
from metacheck.datacheck._task_tables import _task_phase_values
from metacheck.datacheck._task_versions import _task_versions
from metacheck.utils import options
from tests.datacheck_tasks.helpers import (
    one_file,
    save,
    standard,
    stroop_files,
    stroop_table,
    tasks_in,
)

pytestmark = pytest.mark.filterwarnings("error")


def write_book(path: Path, sheets: dict[str, pd.DataFrame]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with pd.ExcelWriter(path) as book:
        for name, df in sheets.items():
            df.to_excel(book, sheet_name=name, index=False)


# --- a file or a folder per participant ----------------------------------------------------------


def test_the_files_of_the_participants_are_one_task(tmp_path):
    stroop_files(tmp_path)
    (tmp_path / "demographics.csv").write_text("id,age\n1,20\n2,31\n")
    (t,) = tasks_in(tmp_path)
    assert (t["name"], t["name_source"], t["software"]) == (
        "stroop",
        "the names of the files",
        "jsPsych",
    )
    assert len(t["files"]) == t["participants"] == 20
    # the instruction screen is no trial, and practice trials are counted apart
    assert t["trials"] == {"median": 40, "min": 40, "max": 40}
    assert t["practice_trials"] == 4
    assert t["response_options"] == 2
    assert (t["response_time_column"], t["accuracy_column"]) == ("rt", "correct")
    assert t["condition_column"] == "congruency"
    assert {c["name"] for c in t["conditions"]} == {"congruent", "incongruent"}


def test_a_participant_without_a_wrong_answer_belongs_to_the_task_of_the_others(tmp_path):
    sessions = stroop_files(tmp_path)
    for p in (8, 13, 17):
        sessions[p - 1]["correct"] = sessions[p - 1]["correct"].replace("false", "true")
        save(sessions[p - 1], tmp_path / f"stroop_{p:03d}.csv")
    (t,) = tasks_in(tmp_path)
    assert len(t["files"]) == t["participants"] == 20
    assert t["accuracy_column"] == "correct"
    # the mean over all 20 participants of their share of right test trials
    share = [np.mean(s.loc[s["phase"] == "test", "correct"] == "true") for s in sessions]
    assert sum(x == 1 for x in share) >= 3
    assert t["accuracy"]["mean"] == pytest.approx(round(np.mean(share), 4))
    assert t["accuracy"]["n"] == 20
    # also when each participant has a folder
    for p, session in enumerate(sessions, 1):
        save(session, tmp_path / "folders" / f"{p:03d}" / "stroop.csv")
    (t,) = tasks_in(tmp_path / "folders")
    assert (t["participants"], t["accuracy"]["n"]) == (20, 20)
    # a file on its own in which every answer is right has no accuracy column
    save(sessions[7], tmp_path / "alone" / "stroop_008.csv")
    (alone,) = tasks_in(tmp_path / "alone")
    assert "accuracy_column" not in alone


def test_a_participant_without_a_wrong_answer_and_without_response_times(tmp_path):
    # (R: U306: the file has neither response times nor two kinds of answers, and was left out)
    for p in range(1, 7):
        d = one_file(p).drop(columns="rt")
        save(d.assign(correct=1) if p == 3 else d, tmp_path / "a" / f"memory_{p}.csv")
    (t,) = tasks_in(tmp_path / "a")
    assert len(t["files"]) == t["participants"] == t["accuracy"]["n"] == 6
    assert t["accuracy"]["mean"] == pytest.approx((5 * 0.75 + 1) / 6, abs=1e-4)
    # right answers alone are no trials when no other file scores answers
    save(one_file(3).drop(columns="rt").assign(correct=1), tmp_path / "b" / "memory_3.csv")
    assert tasks_in(tmp_path / "b") == []


def test_a_participant_without_a_wrong_answer_in_a_sheet(tmp_path):
    sheets = {f"{p:03d}AB1": one_file(p).drop(columns="participant") for p in range(1, 7)}
    sheets["001AB1"]["correct"] = 1
    write_book(tmp_path / "pointing.xlsx", sheets)
    (t,) = tasks_in(tmp_path)
    assert t["accuracy_column"] == "correct"
    assert t["participants"] == t["accuracy"]["n"] == t["response_time"]["n"] == 6
    assert t["accuracy"]["mean"] == pytest.approx((5 * 0.75 + 1) / 6, abs=1e-4)


def test_one_folder_per_participant_is_one_task(tmp_path):
    for p in ("anna", "ben", "cleo", "dev"):
        save(one_file(p), tmp_path / "a" / "raw" / p / f"{p}_session.csv")
    (t,) = tasks_in(tmp_path / "a")
    assert len(t["files"]) == t["participants"] == 4
    # folders that each hold several participants stay tasks of their own
    for e in ("exp1", "exp2", "exp3"):
        people = [one_file(f"{e}_p{p}") for p in range(5)]
        save(pd.concat(people), tmp_path / "b" / e / "trials.csv")
    assert len(tasks_in(tmp_path / "b")) == 3


def test_a_participants_folder_further_up_is_one_task_named_as_bids_names_it(tmp_path):
    for p in range(1, 5):
        for task in ("risk", "ambiguity"):
            d = one_file(f"{task}{p}").drop(columns="participant")
            save(d, tmp_path / "raw" / f"sub-{p:02d}" / "beh" / f"sub-{p:02d}_task-{task}_beh.csv")
    tasks = tasks_in(tmp_path)
    assert {t["name"] for t in tasks} == {"risk", "ambiguity"}
    assert [t["participants"] for t in tasks] == [len(t["files"]) for t in tasks] == [4, 4]
    # the participant's code in a BIDS name can have letters
    assert _task_file_family("x/sub-5d87a3c_task-risk_run-1_events.tsv") == _task_file_family(
        "x/sub-9fa001b_task-risk_run-2_events.tsv"
    )


def test_folders_of_sessions_are_not_folders_of_participants(tmp_path):
    # (R: U310: the three sessions of a participant were three participants of a task)
    people, sessions = range(1, 7), (1, 2, 3)
    for p in people:
        for s in sessions:
            d = one_file(p, rng=np.random.default_rng(10 * p + s))
            save(d, tmp_path / "a" / f"S{p}" / f"session{s}" / "simon.csv")
            # also a folder per session with a file per participant that names no participant
            save(d.drop(columns="participant"), tmp_path / "b" / f"day{s}" / f"P{p:02d}.csv")
    for deposit in "ab":
        found = tasks_in(tmp_path / deposit)
        assert [(t["participants"], t["trials"]["median"]) for t in found] == [(6, 40)] * 3
    # a folder per run with one table each: the runs can be the participants' codes
    for p in people:
        save(one_file(p).drop(columns="participant"), tmp_path / "c" / f"run{p:02d}" / "data.csv")
    (t,) = tasks_in(tmp_path / "c")
    assert t["participants"] == 6


@pytest.mark.parametrize(
    ("path", "participants"),
    [
        # (R: U311: 12 participants in each)
        ("sub-{p:02d}/func/sub-{p:02d}_task-nback_run-{k}_events.tsv", 6),
        ("data/sub-A{p}_ses-{k}_task-nback_beh.tsv", 6),
        ("P{p:02d}/block{k}.csv", 6),
        ("data/vp_{p}/run_{k}.csv", 6),
        ("P{p:02d}_block{k}.csv", 6),
        ("session{k}_100{p}.csv", 6),
        # a number after the participant's, with fewer values
        ("100{p}_s{k}.csv", 6),
        ("nback_sub{p:02d}_s{k}.csv", 6),
        ("100{p}/s{k}.csv", 6),
        ("S{p}/P{k}.csv", 6),
        # an experiment, a study or a group has participants of its own
        ("exp{k}_s{p:02d}.csv", 12),
        ("s{p:02d}_exp{k}.csv", 12),
        ("nback{k}_vp{p:02d}.csv", 12),
        ("S{k}_{p:02d}.csv", 12),
        # no code of a participant
        ("{p}/{k}.csv", 12),
        ("nback_{p}_{k}.csv", 12),
    ],
)
def test_several_files_of_a_participant_that_the_path_names(tmp_path, path, participants):
    for p in range(1, 7):
        for k in (1, 2):
            d = one_file(10 * p + k).drop(columns="participant")
            file = tmp_path / path.format(p=p, k=k)
            save(d, file, sep="\t" if file.suffix == ".tsv" else ",")
    (t,) = tasks_in(tmp_path)
    assert len(t["files"]) == 12
    assert (t["participants"], t["trials"]["median"]) == (participants, 480 / participants)
    assert "participant_column" not in t


def test_the_participants_code_in_the_file_names_does_not_divide_a_task(tmp_path):
    assert _task_file_family("day1_A15J42M6EC7Y1K.csv", "A15J42M6EC7Y1K") == "day#_#"
    assert _task_file_family("01MG_rw.csv", "1") == "#_rw"
    assert _task_file_family("1back_2.csv", "1") == "#back_#"
    assert _task_file_family("a/stroop_01.csv") == "stroop_#"
    assert _task_file_family("a/flanker_01.csv") == "flanker_#"
    # two participants, whose file names differ in more than a number
    for p in ("lxjzpv", "pzqdmk"):
        save(one_file(p), tmp_path / "a" / f"{p}.csv")
    assert [t["participants"] for t in tasks_in(tmp_path / "a")] == [2]
    # one name in every file, and in some rows none, is no participant's
    for p in range(1, 4):
        d = one_file(p)
        d["participant"] = [None, *["PARTICIPANT"] * 39]
        save(d, tmp_path / "b" / f"run{p}.csv")
    assert tasks_in(tmp_path / "b")[0]["participants"] == 3
    # two tasks of the same participants stay two
    for p in ("lxjzpv", "pzqdmk", "wwkabc"):
        for task in ("stroop", "flanker"):
            rng = np.random.default_rng(list((p + task).encode()))
            save(one_file(p, rng=rng), tmp_path / "c" / f"{p}_{task}.csv")
    assert [t["participants"] for t in tasks_in(tmp_path / "c")] == [3, 3]
    # the code in two parts of the path, in an archive per participant
    for p, letter in (("11", "a"), ("12", "b"), ("13", "c")):
        archive = tmp_path / "d" / ".archive_members" / f"download_{letter}.contents"
        save(one_file(f"90{p}"), archive / f"sub-{p}" / f"sub-{p}.results" / f"90{p}-words.csv")
    assert [t["participants"] for t in tasks_in(tmp_path / "d")] == [3]


def test_the_default_participant_number_of_the_software_is_one_participant_per_file(tmp_path):
    for p, session in enumerate(stroop_files(tmp_path, n=8), 1):
        session["subject_nr"] = 1 if p == 1 else 0
        save(session, tmp_path / f"stroop_{p:03d}.csv")
    assert tasks_in(tmp_path)[0]["participants"] == 8


def test_participants_with_the_same_number_of_right_answers_are_no_copies(tmp_path):
    # (R: U302: without response times, two files with as many rows and right answers were a
    # copy of each other)
    rng = np.random.default_rng(1)
    for p in range(1, 13):
        right = rng.permutation([1] * (14 + p % 3) + [0] * (6 - p % 3))
        d = pd.DataFrame({"word": [f"w{k}" for k in range(20)], "correct": right})
        save(d, tmp_path / f"recognition_{p:02d}.csv")
    (t,) = tasks_in(tmp_path)
    assert t["participants"] == 12
    assert t["accuracy"]["mean"] == 0.75


def test_the_order_of_the_answers_tells_participants_apart(tmp_path):
    # (as many right answers in each file, and no column with the stimulus or the response)
    k = np.arange(12)
    for p, right in enumerate(("111111000000", "000000111111", "101010101010", "110011001100"), 1):
        d = pd.DataFrame(
            {"trial": k, "condition": ["a", "b"] * 6, "correct": list(map(int, right))}
        )
        save(d, tmp_path / "a" / f"memory_{p}.csv")
        # the same answers in conditions of another order
        d = pd.DataFrame(
            {"trial": k, "condition": np.roll(["a"] * 6 + ["b"] * 6, p), "correct": k % 2}
        )
        save(d, tmp_path / "b" / f"memory_{p}.csv")
    assert [t["participants"] for t in tasks_in(tmp_path / "a")] == [4]
    assert [t["participants"] for t in tasks_in(tmp_path / "b")] == [4]
    # a copy with the participants in another order is a copy
    people = [one_file(p).drop(columns="rt") for p in range(1, 7)]
    save(pd.concat(people), tmp_path / "c" / "memory_1.csv")
    save(pd.concat(people[::-1]), tmp_path / "c" / "memory_2.csv")
    (t,) = tasks_in(tmp_path / "c")
    assert (t["participants"], t["trials"]["median"], len(t["files"])) == (6, 40, 2)


# --- the sheets of a workbook --------------------------------------------------------------------


def test_a_workbook_with_a_sheet_per_participant_is_one_task(tmp_path):
    sheets = {f"{p:03d}AB1": one_file(p).drop(columns="participant") for p in range(1, 7)}
    write_book(tmp_path / "a" / "eyetracking_pre.xlsx", sheets)
    (t,) = tasks_in(tmp_path / "a")
    assert t["name"] == "eyetracking_pre"
    # each sheet is a participant (R counts one in all: U303)
    assert t["participants"] == 6
    assert t["trials"]["median"] == 40
    # sheets named after experiments stay apart
    write_book(
        tmp_path / "b" / "all.xlsx", {f"Exp{k}": d for k, d in enumerate(sheets.values(), 1)}
    )
    assert len(tasks_in(tmp_path / "b")) == 6


def test_a_workbook_per_participant_with_a_sheet_named_as_the_file_is_one_task(tmp_path):
    rng = np.random.default_rng(1)
    people = ("ac", "bd", "ce", "df")
    for p in people:
        sheets = {s: one_file(p, rng=rng).drop(columns="participant") for s in (p, "practice list")}
        write_book(tmp_path / "a" / f"{p}.xlsx", sheets)
    assert [t["participants"] for t in tasks_in(tmp_path / "a")] == [4, 4]
    # folders of experiments with such files are tasks of their own
    for e, letter in enumerate("abc", 1):
        for p in people:
            d = one_file(p, rng=rng).drop(columns="participant")
            save(d, tmp_path / "b" / f"Exp {e}" / f"{p}{letter}.csv")
    assert [t["participants"] for t in tasks_in(tmp_path / "b")] == [4, 4, 4]


def test_the_phases_of_a_task_are_listed(tmp_path):
    assert _task_phase_values(["learning", "test"])
    assert _task_phase_values(["explore", "generalize", "recognition_t"])
    assert _task_phase_values(["encoding_1", "retrieval_1"])
    assert not _task_phase_values(["wm", "ltm"])
    assert not _task_phase_values(["stroop", "flanker"])
    assert not _task_phase_values(["test"])
    d = pd.concat([one_file(f"p{p}", 80) for p in range(6)], ignore_index=True)
    save(
        d.assign(phase=np.tile(np.repeat(["learning", "test"], 40), 6)),
        tmp_path / "a" / "memory.csv",
    )
    (t,) = tasks_in(tmp_path / "a")
    assert t["phases"] == ["learning", "test"]
    # a column of parts that names tasks still divides the table
    save(d.assign(phase=np.tile(np.repeat(["wm", "ltm"], 40), 6)), tmp_path / "b" / "memory.csv")
    assert [t["name"] for t in tasks_in(tmp_path / "b")] == ["ltm", "wm"]
    # sheets named after phases
    halves = {"learning": d.iloc[:240], "test": d.iloc[240:]}
    write_book(tmp_path / "c" / "motor.xlsx", halves)
    (t,) = tasks_in(tmp_path / "c")
    assert (t["name"], t["phases"]) == ("motor", ["learning", "test"])


# --- the same trials twice -----------------------------------------------------------------------


def test_the_same_trials_in_several_versions_are_one_task_described_from_the_largest(tmp_path):
    rng = np.random.default_rng(3)
    ten = np.repeat(range(10), 30)
    raw = standard(ten, np.round(rng.uniform(300, 900, 300)))
    cleaned = raw[(raw[".participant"].astype(int) < 8) & (raw[".rt"] < 850)]
    other = standard(ten, np.round(rng.uniform(300, 900, 300)))
    assert _task_versions([cleaned, raw, other]).of == [1, 1, 2]
    # participants named otherwise: response times that are no whole numbers tell
    precise = standard(ten, rng.uniform(0.3, 0.9, 300))
    renamed = precise.iloc[:240].assign(
        **{".participant": "p" + precise[".participant"].iloc[:240]}
    )
    assert _task_versions([precise, renamed]).of == [0, 0]
    # without response times: the same rows and right answers per participant
    scored = standard(ten, np.nan, rng.uniform(size=300) > 0.3)
    assert _task_versions([scored, scored.iloc[:240]]).of == [0, 0]
    assert _task_versions([scored, standard(ten, np.nan, rng.uniform(size=300) > 0.3)]).of == [0, 1]
    # a file of all tasks beside a file per task: the tasks stay
    assert _task_versions([pd.concat([raw, other]), raw, other]).of == [0, 1, 2]
    # in a repository
    full = pd.concat([one_file(f"p{p}") for p in range(1, 9)])
    save(full, tmp_path / "raw" / "trials.csv")
    clean = full[(full["participant"] != "p8") & (full["rt"] > 320)]
    save(clean, tmp_path / "processed" / "trials_clean.csv")
    (t,) = tasks_in(tmp_path)
    assert t["participants"] == 8
    assert t["files"] == ["raw/trials.csv"]
    assert t["versions"] == ["processed/trials_clean.csv"]


def test_many_tables_are_compared_for_versions_as_two_are():
    rng = np.random.default_rng(4)
    who = np.repeat([f"p{p}" for p in range(6)], 60)
    raw = standard(who, np.round(rng.uniform(300, 900, 360), 2))
    other = standard(who, np.round(rng.uniform(300, 900, 360), 2))
    renamed = raw[raw[".rt"] > 350]
    renamed = renamed.assign(**{".participant": "anon" + renamed[".participant"]})
    assert _task_versions([raw, other, renamed, raw.iloc[:200]]).of == [0, 1, 0, 0]
    assert _task_versions([raw]).of == [0]
    assert _task_versions([]).of == []


def test_a_part_inside_a_part_and_the_sum_of_two_tasks():
    rng = np.random.default_rng(5)
    who = np.repeat([f"p{p}" for p in range(8)], 60)
    all_exp = standard(who, np.round(rng.uniform(300, 900, 480), 2))
    exp1 = all_exp.iloc[:360]
    assert _task_versions([all_exp, exp1, exp1[exp1[".rt"] > 320]]).of == [0, 0, 0]
    # seconds against milliseconds
    in_s = exp1.iloc[:300].assign(**{".rt": exp1[".rt"].iloc[:300] / 1000})
    assert _task_versions([exp1, in_s]).of == [0, 0]
    # two tasks of the same participants and the table that is their sum
    a, b = exp1, standard(who[:360], np.round(rng.uniform(300, 900, 360), 2))
    both = pd.concat([a, b])
    got = _task_versions([both, a, b], ["all", "flanker", "stroop"])
    assert (got.of, got.also[2]) == ([1, 1, 2], [0])
    # the same task in two files and the table of both: one task
    assert _task_versions([both, a, b], ["all", "flanker", "flanker"]).of == [0, 0, 0]


def test_a_copy_counts_its_trials_once(tmp_path):
    d = stroop_table()
    save(d, tmp_path / "a" / "stroop_data.csv")
    save(d, tmp_path / "a" / "stroop_data.tsv", sep="\t")
    (t,) = tasks_in(tmp_path / "a")
    assert t["files"] == ["stroop_data.csv", "stroop_data.tsv"]
    assert (t["participants"], t["trials"]["median"]) == (20, 40)
    # in another folder, with other column names
    save(d, tmp_path / "b" / "stroop_data.csv")
    renamed = d.rename(columns={"rt": "Target.RT", "participant": "Subject"})
    save(renamed, tmp_path / "b" / "export" / "session_export.csv")
    (t,) = tasks_in(tmp_path / "b")
    assert set(t["files"]) == {"stroop_data.csv", "export/session_export.csv"}
    assert t["participants"] == 20
    # a file without response times, downloaded twice
    d = pd.concat([one_file(f"p{p}") for p in range(6)]).drop(columns="rt")
    for folder in ("download_a", "download_b"):
        save(d, tmp_path / "c" / folder / "choices.csv")
    (t,) = tasks_in(tmp_path / "c")
    assert (len(t["files"]), t["participants"]) == (2, 6)


def test_a_copy_of_a_copy_is_listed(tmp_path):
    d = stroop_table()
    save(d, tmp_path / "stroop.csv")
    save(d, tmp_path / "stroop (1).csv")
    save(d, tmp_path / "stroop.txt", sep="\t")
    (t,) = tasks_in(tmp_path)
    assert set(t["files"]) == {"stroop.csv", "stroop (1).csv", "stroop.txt"}
    assert (t["participants"], t["trials"]["median"]) == (20, 40)


def test_files_of_the_same_participants_are_sessions(tmp_path):
    save(stroop_table(seed=3), tmp_path / "stroop_session1.csv")
    save(stroop_table(seed=4), tmp_path / "stroop_session2.csv")
    tasks = tasks_in(tmp_path)
    assert [t["name"] for t in tasks] == ["stroop_session1", "stroop_session2"]
    assert [t["files"] for t in tasks] == [["stroop_session1.csv"], ["stroop_session2.csv"]]
    assert [(t["participants"], t["trials"]["median"]) for t in tasks] == [(20, 40), (20, 40)]


# --- names ---------------------------------------------------------------------------------------


def test_the_name_that_file_names_share():
    assert _task_name_from_files(["stroop_01.csv", "stroop_02.csv"]) == "stroop"
    assert _task_name_from_files(["stroop_s01.csv", "stroop_s12.csv"]) == "stroop"
    assert _task_name_from_files(["StroopS01.csv", "StroopS12.csv"]) == "Stroop"
    assert _task_name_from_files(["gonogo_raw.iqdat"]) == "gonogo"
    assert _task_name_from_files(["flanker_data.csv"]) == "flanker"
    assert _task_name_from_files(["data1.csv", "data2.csv"]) is None
    assert _task_name_from_files(["s1.csv", "s2.csv"]) is None
    assert _task_name_from_files([]) is None
    bids = ["sub-01_task-stroop_beh.tsv", "sub-02_task-stroop_beh.tsv"]
    assert _task_name_from_files(bids) == "stroop"
    assert _task_name_from_files([bids[0], "sub-01_task-flanker_beh.tsv"]) != "stroop"


@pytest.mark.parametrize("name", ["bias", "trials", "words", "compass", "straw"])
def test_a_name_keeps_the_letters_that_only_look_like_a_word_for_data(name):
    # (R: U300: "bias.csv" was the task "bia")
    assert _task_name_from_files([f"{name}.csv"]) == name


def test_a_task_its_files_do_not_name_is_named_by_its_folder():
    def tasks(*files):
        return [{"files": list(f)} for f in files]

    spans = tasks(
        ["exp/Ospan/Data/s1.csv", "exp/Ospan/Data/s2.csv"],
        ["exp/Cspan/Data/s1.csv", "exp/Cspan/Data/s2.csv"],
    )
    named = {"participants": 3, "name": "stroop", "files": ["exp/x/Data/stroop.csv"]}
    out = _task_names_from_folders([*spans, named])
    assert [t["name"] for t in out] == ["Ospan", "Cspan", "stroop"]
    assert out[0]["name_source"] == "the name of the folder"
    assert list(out[2]) == ["name", "participants", "files"]
    assert "name" not in spans[0]
    # a participant's folder, and a folder of data in general, is no name
    for files in (
        (["raw/sub-01/beh/a.csv"], ["raw/sub-06/beh/b.csv"]),
        (["x/raw data/a.csv"], ["x/processed data/b.csv"]),
        # nor a part of the path in which the task's own files differ
        (["x/anna/a.csv", "x/ben/a.csv"], ["x/cleo/b.csv", "x/dev/b.csv"]),
        (["a/b.csv"],),
    ):
        assert _task_names_from_folders(tasks(*files)) == tasks(*files)
    # files at the top are in no folder (R names their task ".": U304)
    out = _task_names_from_folders(tasks(["1.csv", "2.csv"], ["flanker/1.csv"]))
    assert "name" not in out[0]
    assert out[1]["name"] == "flanker"


def test_the_folder_of_an_archive_a_pilot_or_a_stage_of_the_data_names_no_task():
    no_names = [
        "osf.io_download_mdbc7_.contents", ".archive_members", "osf.io_xhe8u", "pilot", "eeg", "sub-01", "raw_data",
        "raw", "processed", "preprocessed", "clean", "cleaned", "derivatives", "source",
    ]  # fmt: skip
    assert all(_matches(_TASK_FOLDER_NOT_NAME_RE, no_names))
    names = [
        "stroop",
        "sustained attention task",
        "main_task",
        "raw_stroop",
        "stroop_raw",
        "cleaning",
        "sources",
    ]
    assert not any(_matches(_TASK_FOLDER_NOT_NAME_RE, names))


def test_the_names_a_study_gives_its_tasks_are_compared_without_version_words():
    assert _task_own_stem({"name": "Exp1_flanker_raw"}) == "flanker"
    assert _task_own_stem({"name": "exp2 flanker clean"}) == "flanker"
    assert _task_own_stem({"name": "opSpanLong"}) == "op span"
    assert _task_own_stem({"files": ["data/study3.csv"]}) == ""
    assert _task_own_stem({"name": "memory_exp1"}) != _task_own_stem({"name": "search_exp1"})


# --- what is no task, and what is not read -------------------------------------------------------


def test_simulated_data_and_a_models_predictions_are_no_tasks(tmp_path):
    simulated = [
        "a/df1_simulated",
        "data/plot_df_hum",
        "faux data/fix",
        "out/model_predictions",
        "simulations/run1",
    ]
    assert all(_matches(_TASK_NOT_DATA_RE, simulated))
    # (the last two are what a study is about: R: U301)
    data = [
        "a/prediction_task/s1",
        "sim/x",
        "data/similarity",
        "models/x",
        "fake_news/trials",
        "tasks/faux pas",
    ]
    assert not any(_matches(_TASK_NOT_DATA_RE, data))
    d = pd.concat([one_file(f"p{p}") for p in range(6)])
    save(d, tmp_path / "trials.csv")
    save(d.sample(frac=1, random_state=1), tmp_path / "trials_simulated.csv")
    assert [t["files"] for t in tasks_in(tmp_path)] == [["trials.csv"]]


def test_a_small_table_of_one_file_without_participants_is_no_task(tmp_path):
    d = pd.DataFrame({"mean_rt": np.linspace(400, 800, 60), "group": ["a", "b"] * 30})
    save(d, tmp_path / "summary.csv")
    assert tasks_in(tmp_path) == []
    assert tasks_in(tmp_path, []) == []
    assert _repo_metadata_tasks(tmp_path, [None, "missing.csv"]) == []


def test_similar_files_without_trials_are_sampled_and_a_task_is_cut_at_max_rows(
    tmp_path, monkeypatch
):
    from metacheck.datacheck import _task_grouping

    for i in range(1, 13):
        save(pd.DataFrame({"estimate": [i]}), tmp_path / "estimates" / f"Results{i:02d}.csv")
    for i in range(1, 15):
        save(one_file(i), tmp_path / f"sub{i:02d}.csv")
    opened: list[str] = []
    screen = _task_grouping._task_file_columns
    monkeypatch.setattr(
        _task_grouping, "_task_file_columns", lambda p: (opened.append(Path(p).name), screen(p))[1]
    )
    (t,) = tasks_in(tmp_path)
    # three of the twelve result files are opened, and every file with trials
    assert sum(name.startswith("Results") for name in opened) == 3
    assert sum(name.startswith("sub") for name in opened) == 14
    assert t["participants"] == 14
    assert "files_read" not in t
    # no more tables are kept once the task has max_rows rows (the first three files of 40 rows)
    (t,) = tasks_in(tmp_path, max_rows=100)
    assert (len(t["files"]), t["files_read"], t["participants"]) == (14, 3, 3)
    # with the option of the data checks off, every file is read
    opened.clear()
    old = options({"metacheck.sample_similar": False})
    try:
        tasks_in(tmp_path)
    finally:
        options(old)
    assert sum(name.startswith("Results") for name in opened) == 12


def test_the_files_can_lie_in_several_places(tmp_path):
    save(one_file("a"), tmp_path / "x" / "1.csv")
    save(one_file("b"), tmp_path / "y" / "2.csv")
    where = {
        "stroop_1.csv": str(tmp_path / "x" / "1.csv"),
        "stroop_2.csv": str(tmp_path / "y" / "2.csv"),
    }
    (t,) = _repo_metadata_tasks(where, list(where))
    assert (t["files"], t["participants"], t["name"]) == (list(where), 2, "stroop")


def test_a_damaged_file_does_not_hide_the_tasks_of_the_others(tmp_path):
    stroop_files(tmp_path, n=4)
    (tmp_path / "broken.xlsx").write_bytes(b"PK\x03\x04 no workbook")
    (tmp_path / "broken.RData").write_bytes(b"RDX3\n no workspace")
    (tmp_path / "broken.sav").write_bytes(b"$FL2 no SPSS file")
    (tmp_path / "broken.json").write_text('{"rt": [1, 2')
    (tmp_path / "broken.mat").write_bytes(b"MATLAB 5.0 MAT-file, damaged")
    (tmp_path / "empty.csv").write_text("")
    assert [t["participants"] for t in tasks_in(tmp_path)] == [4]
