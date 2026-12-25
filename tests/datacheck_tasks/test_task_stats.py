"""The trials in a data file and what they say about a task (R: test-task-stats.R)."""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
from pandas.testing import assert_frame_equal

import metacheck as pc
from metacheck.datacheck._task_files import (
    _task_file_columns,
    _task_file_frames,
    _task_json_table,
    _task_mat_frames,
    _task_psychopy_program,
    _task_read_table,
    _task_session_forms,
)
from metacheck.datacheck._task_grouping import _task_adopt_correct, _Trials
from metacheck.datacheck._task_names import (
    _task_key_column,
    _task_label_stem,
    _task_name_from_columns,
    _task_program_of,
    _task_standard_name,
    _task_standard_names,
)
from metacheck.datacheck._task_roles import (
    _TASK_OCCASION_RE,
    _TASK_PRACTICE_RE,
    _TASK_STD_COLS,
    CodeWords,
    TaskRoles,
    _matches,
    _task_as_number,
    _task_is_survey,
    _task_participant_runs,
    _task_roles,
    _task_rt_name,
)
from metacheck.datacheck._task_stats import (
    _TASK_CONDITION_MIN,
    _task_condition_column,
    _task_condition_points,
    _task_split_half,
    _task_stats,
    _task_trial_rows,
)
from metacheck.datacheck._task_tables import _task_file_tables
from tests.datacheck_tasks.helpers import one_file, save, stroop_files, stroop_table, tasks_in

NO_ROLES: dict[str, str | None] = dict.fromkeys(_TASK_STD_COLS)


@pytest.fixture
def rng() -> np.random.Generator:
    return np.random.default_rng(1)


def trials(**columns) -> pd.DataFrame:
    """A task table: the standard columns that are not given are empty."""
    n = len(next(iter(columns.values())))
    types = {".rt": "float64", ".correct": "boolean"}
    empty = {c: pd.Series([None] * n, dtype=types.get(c, "string")) for c in _TASK_STD_COLS}
    given = {f".{k[1:]}" if k.startswith("_") else k: list(v) for k, v in columns.items()}
    d = pd.DataFrame({**empty, **given})
    return d.astype({c: types.get(c, "string") for c in _TASK_STD_COLS})


# --- the numbers ---------------------------------------------------------------------------------


def test_the_means_the_accuracy_and_the_split_half_reliability(tmp_path):
    sessions = stroop_files(tmp_path)
    test = [s[s["phase"] == "test"] for s in sessions]
    (t,) = tasks_in(tmp_path)
    means = [s.loc[s["correct"] == "true", "rt"].mean() for s in test]
    assert t["response_time"] == {
        "mean": pytest.approx(round(np.mean(means), 2)),
        "sd": pytest.approx(round(np.std(means, ddof=1), 2)),
        "n": 20,
        "unit": "ms",
        "recorded_unit": "ms",
        "trials": "answered correctly",
    }
    share = [np.mean(s["correct"] == "true") for s in test]
    assert t["accuracy"]["mean"] == pytest.approx(round(np.mean(share), 4))
    assert (t["accuracy"]["chance"], t["accuracy"]["near_chance"]) == (0.5, False)
    # stable differences between participants: the halves agree
    assert t["reliability"]["response_time"]["coefficient"] > 0.9
    assert t["reliability"]["response_time"]["n"] == 20
    difference = t["reliability"]["condition_difference"]
    assert difference["contrast"] == "incongruent minus congruent"
    assert difference["coefficient"] > 0.7
    assert difference["response_time"]["mean"] > 50
    assert t["quality"] == {"no_response": 0, "faster_than_200_ms": 0}


def test_response_times_in_seconds_are_given_in_milliseconds(tmp_path):
    stroop_files(tmp_path, seconds=True)
    (t,) = tasks_in(tmp_path)
    assert t["response_time"]["recorded_unit"] == "s"
    assert 300 < t["response_time"]["mean"] < 800


def test_an_infinite_response_time_is_a_missing_one(tmp_path):
    d = pd.concat([one_file(p) for p in range(6)]).astype({"rt": "float64"}).drop(columns="correct")
    d.iloc[::8, d.columns.get_loc("rt")] = np.inf
    save(d, tmp_path / "simon.csv")
    (t,) = tasks_in(tmp_path)
    # (without an answer it is no trial of a task whose answers are not scored)
    assert t["trials"]["median"] == 35
    assert t["response_time"]["n"] == 6


def test_a_comma_of_the_thousands(tmp_path):
    # (R: U375: only the times below 1000 ms count)
    d = pd.concat([one_file(p) for p in range(6)]).assign(rt=lambda d: d["rt"] * 2)
    mean = d[d["correct"] == 1].groupby("participant")["rt"].mean().mean()
    save(d.assign(rt=[f"{x:,}" for x in d["rt"]]), tmp_path / "simon.csv")
    (t,) = tasks_in(tmp_path)
    assert t["response_time"]["mean"] == pytest.approx(mean, abs=0.01)
    # not a comma of the decimals
    assert _task_as_number(["0,912", "1,234", "1,5"]).isna().all()
    assert _task_as_number(["1,234", "2"]).tolist()[1:] == [2]
    assert np.isnan(_task_as_number(["1,234", "2"])[0])


def test_the_split_half_coefficient():
    a = np.arange(1, 11)
    b = [2, 1, 4, 3, 6, 5, 8, 7, 10, 9]
    r = np.corrcoef(a, b)[0, 1]
    assert _task_split_half(a, b) == {"coefficient": round(2 * r / (1 + r), 3), "n": 10}
    # ten participants are needed, and scores that differ
    assert _task_split_half(a[:9], b[:9]) is None
    assert _task_split_half([*a[:9], np.nan], b) is None
    assert _task_split_half(a, [5] * 10) is None
    # halves that correlate at -1/2 would be corrected to -2
    b = [10, 9, 8, 7, 6, 1, 2, 3, 4, 5]
    assert np.corrcoef(a, b)[0, 1] < -1 / 3
    assert _task_split_half(a, b) is None
    # a small negative correlation is still reported
    b = [5, 6, 4, 7, 3, 8, 2, 6, 5, 4]
    r = np.corrcoef(a, b)[0, 1]
    assert -1 / 3 < r < 0
    assert _task_split_half(a, b)["coefficient"] == round(2 * r / (1 + r), 3)


def test_a_part_called_practice_is_the_task_when_every_scored_trial_lies_in_it():
    # a learning task: the training phase is scored, the test phase is not
    d = trials(
        _participant=np.repeat(["a", "b"], 40),
        phase=np.tile(np.repeat(["training", "test"], 20), 2),
        _correct=([True] * 20 + [None] * 20) * 2,
    )
    rows = _task_trial_rows(d)
    assert (rows["trial"].sum(), rows["practice"].sum()) == (40, 0)
    # with scored test trials beside it, the training phase is practice
    d[".correct"] = pd.Series([True] * 80, dtype="boolean")
    rows = _task_trial_rows(d)
    assert (rows["trial"].sum(), rows["practice"].sum()) == (80, 40)
    # conditions called familiar and unfamiliar are no practice
    d["phase"] = np.tile(np.repeat(["SocialFamiliar", "NonsocialUnfamiliar"], 20), 2)
    assert not _task_trial_rows(d)["practice"].any()


def test_words_that_only_look_like_practice_or_a_screen():
    practice = ["practice", "prac1", "training", "demo", "familiarisation", "familiarization block"]
    assert all(_matches(_TASK_PRACTICE_RE, practice))
    # (R: U296)
    other = [
        "constraint",
        "unconstrained",
        "democrat",
        "demographic",
        "practical",
        "traits",
        "familiar",
    ]
    assert not any(_matches(_TASK_PRACTICE_RE, other))
    # (R: U299: endogenous cues were taken as an end screen)
    d = trials(
        _participant=np.repeat(["a", "b"], 40),
        _kind=["endogenous", "exogenous"] * 40,
        _rt=np.linspace(300, 900, 80),
    )
    assert _task_trial_rows(d)["trial"].all()
    d[".kind"] = pd.Series(["trial", "end"] * 40, dtype="string")
    assert _task_trial_rows(d)["trial"].sum() == 40


# --- the condition -------------------------------------------------------------------------------


def test_the_condition_is_no_column_of_answers_or_of_the_participant():
    d = trials(
        _participant=np.repeat(["a", "b"], 10),
        _kind=["x"] * 20,
        key_pressed=["f", "j"] * 10,
        age=np.repeat([20, 30], 10),
        cue=["valid", "invalid"] * 10,
    )
    everything = np.ones(20, dtype=bool)
    assert _task_condition_column(d, everything, NO_ROLES).column == "cue"
    assert _task_condition_column(d.drop(columns="cue"), everything, NO_ROLES) is None


def test_the_condition_has_as_many_trials_of_each_value():
    # two columns the authors' script names: "stage" has 15 and 5 trials per participant, "flanker"
    # 10 and 10
    d = trials(
        _participant=np.repeat(["a", "b", "c"], 20),
        _kind=["x"] * 60,
        _rt=np.arange(501, 561),
        _correct=[1] * 60,
        stage=(["early"] * 15 + ["late"] * 5) * 3,
        flanker=["left", "right"] * 30,
        side=["up", "up", "down", "down"] * 15,
    )
    words = CodeWords(frozenset(("stage", "flanker", "side")))
    got = _task_condition_column(d, np.ones(60, dtype=bool), NO_ROLES, code_words=words)
    # the other columns with enough points are factors of the task too, the balanced one first
    assert got == ("flanker", ["side", "stage"])
    stats = _task_stats(d, NO_ROLES, code_words=words)
    assert stats["condition_column"] == "flanker"
    assert stats["other_condition_columns"] == ["side", "stage"]


def test_a_column_the_scripts_divide_the_data_by_is_preferred_as_the_condition():
    # two columns alike in every other way: the one in the formula wins
    d = trials(
        _participant=np.repeat(["a", "b", "c"], 20),
        hand=["l", "r"] * 30,
        lag=["one", "one", "three", "three"] * 15,
    )
    everything = np.ones(60, dtype=bool)
    words = CodeWords(frozenset(("lag",)), frozenset(("lag",)))
    assert _task_condition_column(d, everything, NO_ROLES, code_words=words).column == "lag"
    assert _task_condition_column(d, everything, NO_ROLES).column == "hand"


def test_the_points_of_a_condition_column():
    points = _task_condition_points("congruency", ["con", "inc"], 0.5, 0, True)
    assert points == 2 + 2 + 0.75 + 2 + 1 + 1 - 0.5
    # a column of answers with numbers as values
    assert _task_condition_points("key_resp", ["1", "2"], 0.5, 0, False) < _TASK_CONDITION_MIN
    d = trials(
        _participant=np.repeat(["a", "b", "c"], 40),
        group=np.repeat(["young", "old", "old"], 40),
        cue=["valid", "invalid"] * 60,
        rare_cue=(["valid"] * 39 + ["invalid"]) * 3,
    )
    # "group" does not change within a participant, so it is no condition of the task
    got = _task_condition_column(d, np.ones(120, dtype=bool), NO_ROLES)
    assert got.column == "cue"
    assert "group" not in got.others


# --- the roles of the columns --------------------------------------------------------------------


def test_the_participant_goes_before_a_session_or_a_trial():
    d = stroop_table(n=6)
    d["session_id"] = [f"{p}_{k // 5}" for k, p in enumerate(d["participant"])]
    d["participantTrialIndex"] = range(len(d))
    assert _task_roles(d.rename(columns={"participant": "user_id"}))[".participant"] == "user_id"
    # Gorilla's private ID before its public one
    ids = {"Participant Public ID": ["a", "b"], "Participant Private ID": ["101", "102"]}
    g = pd.DataFrame({name: np.repeat(v, 30) for name, v in ids.items()})
    assert _task_roles(g)[".participant"] == "Participant Private ID"


def test_a_participant_column_that_is_empty_in_most_trials():
    # a recruitment code written in one row per participant, before "participant"
    d = stroop_table(n=6)
    code = ("557MU" + d["participant"]).where(~d["participant"].duplicated(), "")
    d.insert(0, "Subject", code)
    assert _task_roles(d)[".participant"] == "participant"
    # the only column with a participant's name is kept, also when half empty
    assert _task_roles(d.drop(columns="participant"))[".participant"] == "Subject"


def test_an_unnamed_participant_column_is_found_by_the_order_of_the_rows():
    d = stroop_table(n=6).rename(columns={"participant": "kod"})
    assert _task_roles(d)[".participant"] == "kod"
    # blocked conditions in words fill stretches of rows too, but name no participant
    one = pd.concat([d[d["kod"] == "p01"]] * 3).drop(columns="kod")
    one["emotion"] = np.repeat(["happy", "sad", "angry"], len(one) // 3)
    assert _task_roles(one)[".participant"] is None


def test_a_column_that_numbers_sessions_is_not_the_participant(rng):
    d = pd.DataFrame(
        {"session": np.repeat(range(5), 20), "key": "space", "rt": rng.integers(300, 900, 100)}
    )
    for name in ("session", "Session", "run", "day", "session_nr", "timepoint", "sessions"):
        assert _task_participant_runs(d.rename(columns={"session": name}), ["rt"]) is None, name
    # the same values under a name that says nothing are a participant
    assert _task_participant_runs(d.rename(columns={"session": "code"}), ["rt"]) == 0
    assert _matches(_TASK_OCCASION_RE, ["runner_id"]) == [False]


def test_a_column_that_numbers_the_rows_in_pairs_is_not_the_participant(rng):
    d = pd.DataFrame(
        {
            "id": np.repeat(range(60), 2),
            "Parti_ID": np.repeat(["p1", "p2", "p3"], 40),
            "Trial": np.tile(range(40), 3),
            "RTs": rng.integers(300, 900, 120),
        }
    )
    assert _task_roles(d)[".participant"] == "Parti_ID"
    # alone, the column with few rows per value is still taken
    assert _task_roles(d[["id", "Trial", "RTs"]])[".participant"] == "id"


def test_participants_by_names_that_can_be_something_else(rng):
    who = np.repeat(range(1, 6), 40)
    d = pd.DataFrame(
        {"who": who, "rt": rng.integers(300, 900, 200), "picture": list(range(40)) * 5}
    )

    def named(name: str, **more) -> str | None:
        return _task_roles(d.rename(columns={"who": name}).assign(**more))[".participant"]

    for name in ("ChildID", "Rater.ID", "personal_id", "pNO", "SNo", "Name", "num"):
        assert named(name) == name
    # (R: U294: a name with "resp" in it was an answer)
    for name in ("respondent", "Respondent_ID", "agent_id"):
        assert named(name) == name
    # (found by its name, also when the participants take turns)
    turns = d.assign(who=np.tile(range(1, 6), 40))
    for name in ("partiNr", "PartiNo", "Partipant"):
        assert _task_roles(turns.rename(columns={"who": name}))[".participant"] == name
    for name in ("partition", "particle"):
        assert _task_roles(turns.rename(columns={"who": name}))[".participant"] is None
    # a clearer name goes first
    assert named("SNo", subject=who) == "subject"
    # not a mean or standard deviation of the participant, nor a rating of a value
    assert named("num", subjSD=who * 1.1111 + 0.1234) == "num"
    assert named("participant", subjective_value=range(200)) == "participant"
    # the name of the picture of each trial, and a serial number, are none
    pictures = pd.DataFrame({"name": [f"pic{k % 5}" for k in range(200)], "rt": d["rt"]})
    assert _task_roles(pictures)[".participant"] is None
    serial = _task_roles(pd.DataFrame({"SNo": range(200), "rt": d["rt"]}))
    assert serial[".participant"] is None
    assert not serial.per_participant
    # two experiments beside each other: the participant of the response time's
    two = pd.DataFrame(
        {
            "Experiment 1: ID": np.repeat(range(10), 20),
            "Experiment 2: RT": d["rt"],
            "Experiment 2: ID": who,
        }
    )
    assert _task_roles(two)[".participant"] == "Experiment 2: ID"


def test_the_same_response_time_in_versions_of_one_experiment_and_no_key_to_go_on(rng):
    def version(n1: int, n2: int) -> pd.DataFrame:
        times = rng.uniform(0.5, 2, (3, n1 + n2))
        first = np.arange(n1 + n2) < n1
        return pd.DataFrame(
            {
                "participant": "p1",
                "reading.keys": "space",
                "reading.rt": np.where(np.arange(n1 + n2) < n1 + n2 - 2, times[0], np.nan),
                "q1.keys": np.where(first, rng.integers(1, 8, n1 + n2), np.nan),
                "q1.rt": np.where(first, times[1], np.nan),
                "q2.keys": np.where(first, np.nan, rng.integers(1, 8, n1 + n2)),
                "q2.rt": np.where(first, np.nan, times[2]),
            }
        )

    assert _task_roles(version(40, 32))[".rt"] == "q1.rt"
    assert _task_roles(version(32, 40))[".rt"] == "q1.rt"


def test_the_names_of_response_times():
    names = [
        "cue.RT",
        "cue.RTTime",
        "Target.RTTime",
        "rt",
        "TagRT",
        "reaction_time",
        "start",
        "RTmean",
    ]
    assert _task_rt_name(names) == [True, False, False, True, True, True, False, False]
    # (R: U295: "min", "log", "conf" inside a word)
    assert all(_task_rt_name(["priming_rt", "phonological_rt", "conflict_rt"]))
    assert not any(_task_rt_name(["min_rt", "log_rt", "rt_max", "logRT"]))
    computed = ["LogReadingTime", "LogTransformedRT", "RT_logtransformed", "SumResponseTime"]
    computed += ["rt_minus_baseline", "rt_minutes", "RTmaximum", "MinAnswerTime"]
    assert not any(_task_rt_name(computed))


@pytest.mark.parametrize("column", ["error", "isError", "trial_error", "incorrect"])
def test_an_accuracy_column_that_counts_errors(column, rng):
    d = pd.DataFrame({"participant": np.repeat(range(5), 40), "rt": rng.integers(300, 900, 200)})
    d[column] = (np.arange(200) % 10 == 0).astype(int)
    roles = _task_roles(d)
    assert (roles[".correct"], roles.error) == (column, True)


def test_a_survey_without_participants_and_response_times_is_no_task(tmp_path):
    n = 300
    survey = pd.DataFrame({"StartDate": range(n), "EndDate": range(n), "Duration (in seconds)": 60})
    survey["Q1_correct"] = [0, 1] * (n // 2)
    assert _task_is_survey(survey)
    ids = pd.DataFrame({"ID_global": [f"k{i}" for i in range(n)], "correct": [0, 1] * (n // 2)})
    assert _task_is_survey(ids)
    # trials with their own numbers, and pictures that differ in each trial, are none
    d = pd.DataFrame({"V1": range(1, n + 1), "trial_id": [f"t{i}" for i in range(n)]})
    d["stimulus"] = [f"s{i}" for i in range(n)]
    d["correct"] = [0, 1] * (n // 2)
    assert not _task_is_survey(d)
    save(survey, tmp_path / "survey.csv")
    assert _task_file_tables(str(tmp_path / "survey.csv")) is None
    save(d, tmp_path / "trials.csv")
    assert len(_task_file_tables(str(tmp_path / "trials.csv")).tables[""]) == n


def test_a_file_without_errors_takes_the_accuracy_column_of_a_scored_file_of_its_folder():
    def entry(file: str, answers: list[int], correct: str | None) -> _Trials:
        roles = TaskRoles({**NO_ROLES, ".rt": "rt", ".correct": correct})
        roles.correct_one_value = None if correct else "correct"
        d = trials(_rt=range(1, 13)).assign(rt=range(1, 13), correct=answers)
        return _Trials(d, file, "", None, None, roles, [])

    scored = entry("a/s1.csv", [1, 0] * 6, "correct")
    right = entry("a/s2.csv", [1] * 12, None)
    elsewhere = entry("b/s3.csv", [1] * 12, None)
    key = elsewhere.key
    _task_adopt_correct([scored, right, elsewhere])
    assert right.key == scored.key
    assert right.roles[".correct"] == "correct"
    assert right.table[".correct"].all()
    # no scored table in folder b: unchanged
    assert elsewhere.key == key
    assert elsewhere.roles[".correct"] is None


# --- the tables in a file ------------------------------------------------------------------------


def test_a_task_column_divides_a_file_only_when_the_tasks_follow_each_other(tmp_path):
    d = stroop_table()
    # task switching: the task changes from trial to trial, one task
    switching = d.assign(task=np.where(d["trial_index"] % 2 == 0, "colour", "word"))
    save(switching, tmp_path / "switching.csv")
    found = _task_file_tables(str(tmp_path / "switching.csv"))
    assert list(found.tables) == [""]
    assert found.label_source is None
    # two tasks, one after the other
    blocked = d.assign(task=np.where(d["trial_index"] <= 23, "colour", "word"))
    save(blocked, tmp_path / "blocked.csv")
    found = _task_file_tables(str(tmp_path / "blocked.csv"))
    assert list(found.tables) == ["colour", "word"]
    assert found.label_source == "the column task"


def test_the_parts_of_a_study_keep_their_practice(tmp_path):
    d = stroop_table()
    # practice, then learning and test parts that follow each other; the instruction row belongs to
    # no part
    part = np.where(d["trial_index"] <= 25, "learning", "transfer")
    part = np.where(d["phase"] == "practice", "practice", part)
    d["stage"] = np.where(d["trial_type"] == "instructions", "instructions", part)
    save(d, tmp_path / "stages.csv")
    found = _task_file_tables(str(tmp_path / "stages.csv"))
    assert found.label_source == "the column stage"
    assert list(found.tables) == ["learning", "transfer"]
    learning = found.tables["learning"]
    assert (learning["stage"] == "practice").sum() == 80
    assert "instructions" not in learning["trial_type"].tolist()
    first, second = tasks_in(tmp_path)
    assert (first["name"], second["name"]) == ("learning", "transfer")
    assert first["practice_trials"] == 4
    assert first["trials"]["median"] == second["trials"]["median"] == 20
    # parts named by numbers get the column's name
    save(d.assign(stage=np.where(d["trial_index"] <= 25, "1", "2")), tmp_path / "numbered.csv")
    found = _task_file_tables(str(tmp_path / "numbered.csv"))
    assert list(found.tables) == ["stage 1", "stage 2"]


def test_a_heading_that_is_repeated_in_the_table_is_no_participant(tmp_path, rng):
    d = pd.DataFrame({"subject": np.repeat([1, 2, 3], 20), "rt": rng.integers(300, 900, 60)})
    lines = d.to_csv(index=False).splitlines()
    lines.insert(21, "subject,rt")
    (tmp_path / "joined.csv").write_text("\n".join(lines))
    table = _task_file_tables(str(tmp_path / "joined.csv")).tables[""]
    assert len(table) == 60
    assert sorted(table[".participant"].unique()) == ["1", "2", "3"]


def test_an_inquisit_file_of_all_participants_is_one_task(tmp_path, rng):
    d = pd.DataFrame(
        {
            "date": "2024-01-01",
            "subject": np.repeat(range(1, 13), 30),
            "blockcode": (["practice"] * 6 + ["test"] * 24) * 12,
            "blocknum": ([1] * 6 + [2] * 24) * 12,
            "trialcode": ["go", "go", "nogo"] * 120,
            "trialnum": list(range(1, 31)) * 12,
            "response": [57, 57, 0] * 120,
            "correct": rng.binomial(1, 0.9, 360),
            "latency": rng.integers(300, 700, 360),
            "stimulusitem1": "X",
        }
    )
    save(d, tmp_path / "gonogo_raw.iqdat", sep="\t")
    (t,) = tasks_in(tmp_path)
    assert (t["name"], t["software"], t["participants"]) == ("gonogo", "Inquisit", 12)
    assert (t["participant_column"], t["condition_column"]) == ("subject", "trialcode")
    assert (t["trials"]["median"], t["practice_trials"]) == (24, 6)


def test_the_version_lines_that_inquisit_writes_between_the_rows(tmp_path):
    names = [
        "date",
        "time",
        "subject",
        "trialcode",
        "blocknum",
        "trialnum",
        "response",
        "correct",
        "latency",
    ]
    rows = [
        f"051710\t12:32\t{101 + k // 6}\ttrial\t1\t{k % 6}\t23\t1\t{400 + k}" for k in range(24)
    ]
    lines = ["\t".join(names), "Inq.3.0.2.0", *rows[:12], "Inq.3.0.2.0", *rows[12:]]
    (tmp_path / "raw.dat").write_text("\n".join(lines) + "\n")
    df = _task_read_table(str(tmp_path / "raw.dat"))
    assert len(df) == 24
    assert set(names) <= set(df.columns)
    roles = _task_roles(df)
    assert (roles[".rt"], roles[".participant"]) == ("latency", "subject")


def test_columns_separated_by_spaces(tmp_path):
    # as write.table() of R writes them: each row starts with its name
    lines = [
        '"subject" "word shown" "RT"',
        *(f'"{k}" {k % 3} "a b" {500 + k}' for k in range(1, 31)),
    ]
    (tmp_path / "trials.txt").write_text("\n".join(lines) + "\n")
    df = _task_read_table(str(tmp_path / "trials.txt"))
    assert list(df.columns) == ["subject", "word shown", "RT"]
    assert df["RT"].tolist() == list(range(501, 531))
    assert _task_file_columns(str(tmp_path / "trials.txt")) == ["subject", "word shown", "RT"]


def test_the_names_of_the_columns_below_a_title(tmp_path):
    # (R: U298: E-DataAid writes the name of the file above the names of the columns)
    d = pd.concat([one_file(p) for p in range(1, 9)], ignore_index=True)
    above = "C:\\data\\Simon_merged.emrg2\n"
    table = d.to_csv(index=False, sep="\t", lineterminator="\n")
    (tmp_path / "Simon_merged.txt").write_text(above + table)
    assert _task_file_columns(str(tmp_path / "Simon_merged.txt")) == list(d.columns)
    (t,) = tasks_in(tmp_path)
    assert (t["participants"], t["trials"]["median"]) == (8, 40)


def test_empty_edataid_file_does_not_fail(tmp_path, monkeypatch):
    from metacheck.datacheck import files as files_mod
    from metacheck.datacheck._task_files import _task_without_version_lines

    # Header-only E-DataAid exports (UTF-8 and UTF-16) return an empty table instead of crashing.
    utf8 = tmp_path / "only_header.txt"
    utf8.write_text("C:\\data\\Empty.edat2\n")
    df_utf8 = _task_read_table(str(utf8))
    assert df_utf8 is None or df_utf8.empty

    utf16 = tmp_path / "only_header_u16.txt"
    utf16.write_bytes("C:\\data\\Empty.emrg2\n".encode("utf-16"))
    df_utf16 = _task_read_table(str(utf16))
    assert df_utf16 is None or df_utf16.empty

    # Even if the file is empty when opened after _read_head_lines detects an E-DataAid header,
    # next(rows, None) avoids raising StopIteration / RuntimeError.
    empty = tmp_path / "truncated.txt"
    empty.write_bytes(b"")
    monkeypatch.setattr(files_mod, "_read_head_lines", lambda *_a, **_k: ["C:\\data\\Empty.edat2"])
    with _task_without_version_lines(str(empty)) as clean:
        assert Path(clean).read_bytes() == b""


def test_a_table_is_not_changed(tmp_path):
    d = pd.concat([one_file(p) for p in range(1, 4)], ignore_index=True)
    before = d.copy()
    found = _task_file_tables(str(tmp_path / "trials.csv"), d)
    assert found.roles[".rt"] == "rt"
    assert_frame_equal(d, before)


# --- JSON and MATLAB -----------------------------------------------------------------------------


def json_trials(who: str) -> list[dict[str, object]]:
    d = one_file(who).rename(columns={"participant": "subject"})
    return json.loads(d.assign(correct=d["correct"] == 1).to_json(orient="records"))


def test_the_forms_in_which_programs_save_trials_as_json(tmp_path):
    def read(name: str, text: str, **limits) -> pd.DataFrame | None:
        (tmp_path / name).write_text(text)
        return _task_json_table(str(tmp_path / name), **limits)

    # an array of objects, as jsPsych saves it
    first = json_trials("a")
    got = read("a.json", json.dumps(first))
    assert got.shape == (40, 4)
    assert got["rt"].tolist() == [t["rt"] for t in first]
    # one object per line
    assert read("b.jsonl", "\n".join(map(json.dumps, first))).shape == (40, 4)
    # one participant's array per line: the rows of all, numbered
    both = read("cd.txt", "\n".join(json.dumps(json_trials(p)) for p in "cd"))
    assert len(both) == 80
    assert both["json_record"].unique().tolist() == [1, 2]
    assert both["rt"].dtype.kind in "if"
    # an object with the array among its members; an array in a cell is text, an object columns
    nested = [{**t, "keys": ["f", "j"], "response": {"key": "f"}} for t in first]
    inner = read("e.json", json.dumps({"version": "1", "data": nested}))
    assert len(inner) == 40
    assert inner["keys"][0] == "f, j"
    assert inner["response.key"][0] == "f"
    # no table, a file that is no JSON, a file that is too large, a missing file
    assert read("package.json", '{"name": "package", "version": "1.0"}') is None
    assert read("bad.json", "not json at all") is None
    assert read("empty.json", "") is None
    assert read("a.json", json.dumps(first), max_bytes=10) is None
    assert _task_json_table(str(tmp_path / "none.json")) is None


def test_the_json_files_of_participants_are_one_task(tmp_path):
    for p in ("p1", "p2", "p3"):
        (tmp_path / f"stroop_{p}.json").write_text(json.dumps(json_trials(p)))
    (t,) = tasks_in(tmp_path)
    assert (t["participants"], t["response_time_column"]) == (3, "rt")
    assert t["condition_column"] == "condition"


def test_matlab_structures_with_one_value_per_trial(tmp_path, rng):
    from scipy.io import savemat

    def frames(name: str, variables: dict[str, object], **limits) -> dict[str, pd.DataFrame] | None:
        savemat(tmp_path / name, variables)
        return _task_mat_frames(str(tmp_path / name), **limits)

    # fields that are lists of one value per trial, and one of another length
    n = 40
    lists = {
        "RT": rng.uniform(0.3, 0.9, n),
        "Corrects": np.tile([1, 1, 1, 0], n // 4),
        "Condition": np.array(["left", "right"] * (n // 2), dtype=object),
        "settings": [1, 2, 3],
    }
    got = frames("s1.mat", {"results": lists})
    assert list(got) == ["results"]
    assert set(got["results"].columns) == {"RT", "Corrects", "Condition"}
    assert got["results"]["RT"].tolist() == lists["RT"].tolist()
    assert got["results"]["Condition"].tolist() == lists["Condition"].tolist()
    assert list(_task_file_frames(str(tmp_path / "s1.mat"), min_tables=1)) == ["results"]
    # fields that are matrices of blocks by trials
    matrix = np.arange(32).reshape(4, 8) / 10
    blocks = frames("s2.mat", {"data": {"RT": matrix, "accuracy": np.ones((4, 8)), "Subject": 1}})
    blocks = blocks["data"]
    assert len(blocks) == 32
    assert (blocks["mat_row"].max(), blocks["mat_column"].max()) == (4, 8)
    row = blocks[(blocks["mat_row"] == 2) & (blocks["mat_column"] == 5)]
    assert row["RT"].item() == matrix[1, 4]
    # one element of a structure array per trial
    array = np.array(
        [(0.1 * k, k % 2) for k in range(1, 21)], dtype=[("RT", object), ("acc", object)]
    )
    trial = frames("s3.mat", {"trial": array})["trial"]
    assert trial["RT"].tolist() == pytest.approx([0.1 * k for k in range(1, 21)])
    # a matrix outside a structure has no column names
    assert frames("m.mat", {"Data": np.arange(60).reshape(20, 3)}) == {}
    (tmp_path / "bad.mat").write_text("no MATLAB file")
    assert _task_mat_frames(str(tmp_path / "bad.mat")) is None
    assert _task_mat_frames(str(tmp_path / "s1.mat"), max_bytes=10) is None


def test_the_matlab_files_of_participants_are_one_task(tmp_path, rng):
    from scipy.io import savemat

    for p in range(1, 5):
        fields = {"RT": rng.uniform(0.3, 0.9, 40), "accuracy": np.tile([1, 1, 1, 0], 10)}
        savemat(tmp_path / f"search_{p}.mat", {"results": fields})
    (t,) = tasks_in(tmp_path)
    assert (t["name"], t["participants"], t["trials"]["median"]) == ("search", 4, 40)
    assert t["response_time"]["recorded_unit"] == "s"
    assert t["accuracy"]["mean"] == 0.75


def test_matlab_decompression_bomb_is_rejected_without_loading(tmp_path, rng, monkeypatch):
    import struct
    import zlib

    import scipy.io

    # A normal compressed MAT v5 file still loads cleanly.
    normal = tmp_path / "normal.mat"
    fields = {"RT": rng.uniform(0.3, 0.9, 20), "accuracy": np.tile([1, 0], 10)}
    scipy.io.savemat(normal, {"results": fields}, do_compression=True)
    loaded = _task_mat_frames(str(normal))
    assert loaded is not None and list(loaded) == ["results"]
    assert len(loaded["results"]) == 20

    def _write_mat5(dest: Path, inner_bytes: bytes) -> None:
        header = b"MATLAB 5.0 MAT-file" + b" " * (124 - 19) + b"\x00\x01IM"
        payload = zlib.compress(inner_bytes)
        dest.write_bytes(header + struct.pack("<II", 15, len(payload)) + payload)

    # 1) Tiny on disk, declares a 500 MB miMATRIX in its compressed tag (caught before loading).
    declared_bomb = tmp_path / "declared_bomb.mat"
    _write_mat5(declared_bomb, struct.pack("<II", 14, 500 * 1024**2) + b"\x00" * 64)

    # 2) Inner tag lies (claims 16 bytes) while actual zlib stream expands past max_uncompressed_bytes.
    lying_bomb = tmp_path / "lying_bomb.mat"
    _write_mat5(lying_bomb, struct.pack("<II", 14, 16) + b"\x00" * (2 * 1024**2))

    monkeypatch.setattr(
        scipy.io,
        "loadmat",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("loadmat must not be called")),
    )
    assert _task_mat_frames(str(declared_bomb)) is None
    assert _task_mat_frames(str(lying_bomb), max_uncompressed_bytes=1024**2) is None


# --- PsychoPy ------------------------------------------------------------------------------------

PSYEXP = """<?xml version="1.0" ?>
<PsychoPy2experiment encoding="utf-8" version="2026.1.1">
<Settings><Param val="gaze" valType="str" updates="None" name="expName"/></Settings>
<Routines/><Flow><LoopInitiator loopType="TrialHandler" name="trials">
<Param name="conditions" val="[{'validity': 'valid', 'corrAns': 'f'}, {'validity': 'invalid', 'corrAns': 'j'}]"/>
<Param name="conditionsFile" val="conditions.xlsx"/><Param name="isTrials" val="True"/>
<Param name="nReps" val="5"/></LoopInitiator></Flow></PsychoPy2experiment>
"""


def test_the_files_psychopy_saves_of_a_session_are_one_task_linked_to_its_program(
    tmp_path, monkeypatch
):
    from metacheck.datacheck import _task_grouping

    stamp = "2026-03-06_15h07.09.142"
    paths = [
        f"d/01_s_{stamp}.csv", f"d/01_s_{stamp}.xlsx", f"d/01_s_{stamp}_trials_2.csv", f"e/01_s_{stamp}_trials.csv",
        "d/x.csv", "d/02_s_2020_May_19_1620.csv", "d/02_s_2020_May_19_1620.xlsx",
    ]  # fmt: skip
    assert _task_session_forms(paths) == [None, 0, 0, None, None, None, 5]
    assert _task_session_forms([]) == []

    for p in ("anna", "ben", "cleo"):
        d = one_file(p).assign(expName="gaze", psychopyVersion="2026.1.1", frameRate=60)
        d["trials.thisN"] = range(40)
        d["validity"] = ["valid", "invalid"] * 20
        d = d.rename(columns={"rt": "key_resp.rt", "correct": "key_resp.corr"}).drop(
            columns="condition"
        )
        d["key_resp.rt"] = d["key_resp.rt"] / 1000
        save(d, tmp_path / "data" / f"{p}_gaze_{stamp}.csv")
        save(d, tmp_path / "data" / f"{p}_gaze_{stamp}_trials.csv")
    (tmp_path / "gaze.psyexp").write_text(PSYEXP)

    program = _task_psychopy_program(str(tmp_path / "gaze.psyexp"))
    assert program["name"] == "gaze"
    assert program["loops"].to_dict("records") == [
        {
            "name": "trials",
            "repetitions": 5,
            "trials": True,
            "conditions_file": "conditions.xlsx",
            "variables": "validity\tcorrAns",
        }
    ]
    assert _task_psychopy_program(str(tmp_path / "none.psyexp")) is None
    programs = {"a/gaze.psyexp": program}
    assert _task_program_of("gaze", programs) == "a/gaze.psyexp"
    assert _task_program_of("gaze trials", programs) == "a/gaze.psyexp"
    assert _task_program_of("stroop", programs) is None
    assert _task_program_of("gaze", {}) is None

    opened: list[str] = []
    real = _task_grouping._task_file_tables

    def spy(path, df=None):
        opened.append(Path(path).name)
        return real(path, df)

    monkeypatch.setattr(_task_grouping, "_task_file_tables", spy)
    (t,) = tasks_in(tmp_path)
    assert (t["participants"], t["program"]) == (3, "gaze.psyexp")
    # the files per loop are listed with the task, and were not read
    assert len(t["files"]) == 6
    assert len(opened) == 3
    assert not any("_trials" in name for name in opened)


# --- the names of tasks --------------------------------------------------------------------------


def test_the_standard_name_from_the_dictionary():
    def name_of(*args) -> str | None:
        found = _task_standard_name(*args)
        return None if found is None else found["standard_name"]

    assert name_of("DFStroop", ["data/sub_01.csv"]) == "Stroop task"
    assert name_of(None, ["gonogo/p1.csv"]) == "go/no-go task"
    assert name_of(None, ["exp/2back_s1.csv"]) == "n-back task"
    assert name_of(None, ["exp/flanker_s1.csv"]) == "Eriksen flanker task"
    # the name with the most words wins
    assert name_of("colorword stroop", ["a/b.csv"]) == "color-word stroop task"
    # no name from a part of a word, or from a measure
    assert name_of(None, ["feedback/s1.csv"]) is None
    assert name_of("reaction time", ["rt/s1.csv"]) is None
    # a one-word name that is an ordinary word, and an acronym: only with the paper
    assert name_of("recall", ["x/recall_1.csv"]) is None
    assert name_of("recall", ["x/recall_1.csv"], "They then did a recall test.") == "recall test"
    assert name_of("IAT", ["exp/s1.csv"]) is None
    found = _task_standard_name("IAT", ["exp/s1.csv"], "the Implicit Association Task was used")
    assert (found["standard_name"], found["confidence"]) == ("Implicit Association Task", "high")
    assert _task_standard_name("stroop", ["a/b.csv"])["confidence"] == "medium"


def test_the_standard_names_of_a_repository():
    tasks = [{"name": "stroop", "files": ["d/s.csv"]}, {"name": "other", "files": ["d/o.csv"]}]
    first, second = _task_standard_names(tasks, pc.demopaper("stroop_effect"))
    assert (first["standard_name"], first["standard_name_confidence"]) == ("Stroop task", "high")
    assert "cognitiveatlas" in first["standard_name_url"]
    assert "standard_name" not in second
    assert "standard_name" not in tasks[0]
    assert _task_standard_names([]) == []


def test_the_task_of_the_paper_names_the_one_task_without_a_name():
    paper = pc.test_paper(["We used the visual search task."] * 3 + ["A picture was shown."])
    unnamed = {"files": ["d/data1.csv"]}
    (t,) = _task_standard_names([unnamed], paper)
    assert t["name_in_paper"] == t["standard_name"] == "visual search task"
    assert t["standard_name_confidence"] == "low"
    # two tasks whose own names differ are different tasks
    tasks = _task_standard_names([{**unnamed, "name": "abc"}, {**unnamed, "name": "xyz"}], paper)
    assert not any("standard_name" in t for t in tasks)
    # the experiments of a study are the same task again
    tasks = _task_standard_names([{**unnamed, "name": "exp1"}, {**unnamed, "name": "exp2"}], paper)
    assert [t["standard_name_confidence"] for t in tasks] == ["low", "low"]


def test_tasks_that_the_cognitive_atlas_does_not_list():
    tasks = pc.tasks()
    added = tasks[tasks["source"] == "metacheck"]
    assert len(added)
    assert (added["atlas_id"] == "").all()
    assert (added["url"] == "").all()
    assert (tasks.loc[tasks["source"] == "cognitive_atlas", "atlas_id"] != "").all()
    assert not added["name"].str.lower().duplicated().any()
    assert _task_standard_name(None, ["exp/dot_probe_s1.csv"])["standard_name"] == "dot-probe task"
    # a word such as "task" inside the name may be left out, and an acronym in brackets after the
    # name is not part of it
    found = _task_standard_name("voluntary switching", ["a/b.csv"])
    assert found["standard_name"] == "voluntary task switching"
    found = _task_standard_name(None, ["ultimatum_game/p1.csv"])
    assert found["standard_name"] == "Ultimatum Game (UG)"
    # no page in the Cognitive Atlas: no address
    (t,) = _task_standard_names([{"name": "dotprobe", "files": ["d/s.csv"]}])
    assert t["standard_name"] == "dot-probe task"
    assert "standard_name_url" not in t


def test_the_columns_of_a_task_and_the_paper_together_give_a_standard_name():
    task = {
        "condition_column": "congruency",
        "conditions": [{"name": "congruent"}, {"name": "incongruent"}],
    }
    simon = [
        "Participants did a Simon task.",
        "The Simon task had 200 trials.",
        "A Stroop task was not used.",
    ]
    found = _task_name_from_columns(task, simon)
    assert (found["standard_name"], found["confidence"]) == ("Simon task", "medium")
    # not without a paper, with one sentence only, or when two tasks that fit are named as often
    assert _task_name_from_columns(task, []) is None
    assert _task_name_from_columns(task, simon[:1]) is None
    stroop = ["A Stroop task followed.", "The Stroop task was short."]
    assert _task_name_from_columns(task, [*simon[:2], *stroop]) is None
    # not when the columns do not fit the task that the paper names
    other = {"condition_column": "group", "conditions": [{"name": "a"}, {"name": "b"}]}
    assert _task_name_from_columns(other, simon) is None
    words = ["A lexical decision task was used.", "In the lexical decision task, words were shown."]
    found = _task_name_from_columns({"condition_column": "Lexicality"}, words)
    assert found["standard_name"] == "lexical decision task"


def test_files_whose_task_names_differ_only_in_a_list_or_version_are_one_task(tmp_path):
    names = {
        "DELONG_LIST_1_random": "DELONG_random",
        "stroop_v2": "stroop",
        "flanker version 3": "flanker",
        "Experiment 1": "Experiment 1",
        "list1": "list1",
        "": "",
    }
    assert {name: _task_label_stem(name) for name in names} == names
    assert _task_label_stem(None) == ""
    assert _task_key_column("quest1.ACC") == "quest.ACC"
    assert _task_key_column("key_resp_2.rt") == "key_resp.rt"
    assert _task_key_column(None) == "NA"
    for p in range(1, 5):
        save(
            one_file(p).assign(experiment=f"stroop_list_{1 + p % 2}"), tmp_path / "a" / f"p{p}.csv"
        )
        save(one_file(p).assign(experiment=f"Experiment {1 + p % 2}"), tmp_path / "b" / f"p{p}.csv")
    (t,) = tasks_in(tmp_path / "a")
    assert (t["name"], t["participants"]) == ("stroop", 4)
    # two experiments stay two tasks
    assert [t["name"] for t in tasks_in(tmp_path / "b")] == ["Experiment 2", "Experiment 1"]
