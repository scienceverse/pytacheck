"""The tables of trials in one data file (port of ``.task_file_tables()`` in ``R/task-stats.R``).

A table can hold several tasks: a column names the task or the part of the study each row belongs
to, or PsychoPy's loops do.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from metacheck._dtypes import INT64, STRING
from metacheck._r.base import r_sorted
from metacheck.datacheck._task_files import _ext, _task_read_table
from metacheck.datacheck._task_names import _common_start
from metacheck.datacheck._task_roles import (
    _TASK_CONDITION_VALUE_RE,
    _TASK_MIN_TRIALS,
    _TASK_PRACTICE_RE,
    _TASK_STAGE_COLS,
    _TASK_STD_COLS,
    _TASK_TASK_COLS,
    TaskRoles,
    _column_names,
    _filled,
    _matches,
    _task_as_correct,
    _task_as_number,
    _task_as_text,
    _task_is_survey,
    _task_roles,
    _task_rt_name,
    _task_software,
)

#: A row that is no trial: a screen of instructions, a fixation cross, a questionnaire page. Matched
#: against what the software calls the kind of row (jsPsych's trial_type, Inquisit's trialcode,
#: E-Prime's Procedure) and against a column that names the part of a trial. (Not "endogenous" and
#: "startle", which are conditions; R: U299.)
_TASK_NOT_TRIAL_RE = (
    r"instruct|intro(?!v)|welcome|consent|debrief|fixat|feedback|^iti$|inter.?trial|"
    r"break(?!fast)|pause|thank|(?<!al)ready|^end(?!o)|[^a-z]end([^a-z]|$)|^start(?!l)|survey|"
    r"demograph|fullscreen|preload|browser|call-function|external-html|^blank|^mask$|questionnaire"
)
#: A part of the study that is no task, by its name in a column that names the parts: pages of
#: questions ("VMIQ2_questions", "sex_question") and checks that the instructions were understood.
_TASK_NOT_TASK_RE = r"(^|[^a-z])questions?([^a-z]|$)|comprehension.?check|attention.?check"
#: Values of a task column that name the part of a trial, not a task.
_TASK_PART_WORDS = frozenset(
    [
        "response",
        "fixation",
        "practice",
        "test",
        "instructions",
        "instruction",
        "feedback",
        "trial",
        "cue",
        "stimulus",
        "prime",
        "target",
        "mask",
        "blank",
        "iti",
        "survey",
        "main",
    ]
)
#: Words that name a phase of one task (its learning and its test, encoding and retrieval), not a
#: task: a column of parts whose values are made of these words alone lists the phases of one task.
_TASK_PHASE_WORDS = frozenset(
    [
        "phase",
        "stage",
        "part",
        "block",
        "blocks",
        "trial",
        "trials",
        "main",
        "experimental",
        "study",
        "learning",
        "learn",
        "relearning",
        "relearn",
        "encoding",
        "encode",
        "acquisition",
        "training",
        "train",
        "exposure",
        "familiarization",
        "familiarisation",
        "habituation",
        "conditioning",
        "extinction",
        "test",
        "testing",
        "retrieval",
        "recall",
        "recognition",
        "generalization",
        "generalisation",
        "generalize",
        "generalise",
        "transfer",
        "probe",
        "baseline",
        "pretest",
        "posttest",
        "pre",
        "post",
        "practice",
        "critical",
        "retention",
        "delay",
        "delayed",
        "immediate",
        "reversal",
        "exploration",
        "explore",
        "exploitation",
        "exploit",
        "sampling",
        "sample",
        "feedback",
        "final",
        "initial",
        "first",
        "second",
        "third",
        "early",
        "late",
    ]
)
#: The most tasks a column divides a table into.
_MOST_TASKS = 12


@dataclass
class TaskTables:
    """The trials of one data file as tables, one per task the file holds.

    ``tables``: by the task's name in the file ("" when the file names none); each has the file's
    own columns and the standard ones. ``roles``: the source column of each standard column, by the
    same name. ``label_source``: where the names are from. ``software``: what wrote the file (None
    for a table the authors made). ``phases``: the phases of the task.
    """

    software: str | None
    roles: TaskRoles
    tables: dict[str, pd.DataFrame]
    label_source: str | None = None
    phases: list[str] = field(default_factory=list)
    table_roles: dict[str, TaskRoles] = field(default_factory=dict)


def _phase_name(name: str) -> bool:
    """Whether a name is made of words for phases, numbers and single letters."""
    words = [w for w in re.split("[^a-z]+", name.lower()) if len(w) > 1]
    return bool(words) and _TASK_PHASE_WORDS.issuperset(words)


def _task_phase_values(v: Any) -> bool:
    """Port of ``.task_phase_values()``: whether the values of a column of parts name phases of one
    task: each is made of phase words, numbers and single letters."""
    values = {t.lower() for t in _task_as_text(v).dropna().unique()}
    words = [w for value in values for w in re.split("[^a-z]+", value) if len(w) > 1]
    return len(values) >= 2 and bool(words) and _TASK_PHASE_WORDS.issuperset(words)


# -----------------------------------------------------------------------------
# The standard columns
# -----------------------------------------------------------------------------


def _task_standardise(df: pd.DataFrame, roles: TaskRoles) -> pd.DataFrame:
    """Port of ``.task_standardise()``: the table with the standard columns taken from its columns
    ``roles``."""

    def source(role: str) -> pd.Series:
        name = roles[role]
        return pd.Series(pd.NA, index=df.index, dtype=STRING) if name is None else df[name]

    correct = _task_as_correct(source(".correct"))
    rt = _task_as_number(source(".rt"))
    standard: dict[str, pd.Series] = {
        role: _task_as_text(source(role))
        for role in _TASK_STD_COLS
        if role not in (".rt", ".correct")
    }
    # (-1 and the like: no response)
    standard[".rt"] = rt.where(~(rt < 0))
    standard[".correct"] = ~correct if roles.error else correct
    own = df.drop(columns=[c for c in _TASK_STD_COLS if c in df.columns])
    return pd.concat([own, pd.DataFrame({role: standard[role] for role in _TASK_STD_COLS})], axis=1)


def _task_part_roles(
    tbl: pd.DataFrame, roles: TaskRoles, software: str | None
) -> tuple[pd.DataFrame, TaskRoles] | None:
    """Port of ``.task_part_roles()``: one part of a divided table, with the roles of the columns
    filled in its own rows; the participant column stays the whole table's (``roles``). None for a
    part with neither response times nor right and wrong answers."""
    other = {*_TASK_STD_COLS, ".file", ".loop"}
    own = [
        j
        for j, name in enumerate(tbl.columns)
        if name not in other and _filled(tbl.iloc[:, j]).any()
    ]
    part = _task_roles(tbl.iloc[:, own], software)
    part[".participant"] = roles[".participant"]
    if not part.measured and part.correct_one_value is None:
        return None
    if (part[".rt"], part[".correct"]) == (roles[".rt"], roles[".correct"]):
        return tbl, roles
    return _task_standardise(tbl, part), part


# -----------------------------------------------------------------------------
# The tasks of a table
# -----------------------------------------------------------------------------


def _runs(values: np.ndarray, who: np.ndarray) -> pd.DataFrame:
    """The stretches of rows of a participant with the same value, in order: ``who``, ``value`` and
    ``rows``. ``values`` and ``who`` are numbers; a row whose value is below 0 is left out."""
    order = np.argsort(who, kind="stable")
    order = order[values[order] >= 0]
    who, values = who[order], values[order]
    start = np.flatnonzero(
        np.r_[True, (who[1:] != who[:-1]) | (values[1:] != values[:-1])][: len(who)]
    )
    return pd.DataFrame(
        {
            "who": who[start],
            "value": values[start],
            "rows": np.diff(np.r_[start, len(who)]),
        }
    )


def _task_split_values(task: pd.Series, who: pd.Series) -> pd.Series | None:
    """Port of ``.task_split_values()``: the task of each row, from the values of a column that
    names the task or the part of the study, for the rows of the participants ``who``; None when
    the column does not divide the table into tasks.

    A value that names practice or a part of a trial gives its rows to the task that follows it for
    that participant (else the one before it), so practice stays with its task; the rows of an
    instruction or end screen belong to no task. The column divides the table when it has at most
    12 tasks, none of them a condition (congruent, valid), and the tasks come one after another: a
    task that changes from trial to trial (task switching) is a condition of one task, so a
    participant's rows of the same task in a row must be at least ``_TASK_MIN_TRIALS`` on average
    (the median over participants).
    """
    who_code = pd.factorize(who.fillna(""))[0]
    codes, names = pd.factorize(task)
    texts: list[str | None] = list(names)
    low = [t.lower() for t in names]
    # (an instruction or end screen belongs to no task, nor does a part of questions or a check of
    # the instructions)
    no_task = _matches(f"(?:{_TASK_NOT_TRIAL_RE})|(?:{_TASK_NOT_TASK_RE})", low)
    practice = _matches(_TASK_PRACTICE_RE, low)
    minor = [
        not n and (t in _TASK_PART_WORDS or p)
        for t, n, p in zip(low, no_task, practice, strict=True)
    ]
    major = [not n and not m for n, m in zip(no_task, minor, strict=True)]
    # blocks of one task ("block1", "block2"): values that differ only by a number at the end and
    # that the same participant has are one task (between participants, "experiment 1" and
    # "experiment 2" stay apart)
    base = [re.sub("[_ .-]*[0-9]+$", "", str(t)) for t in names]
    numbered = [m and b != "" and b != t for m, b, t in zip(major, base, names, strict=True)]
    if any(numbered):
        seen = pd.DataFrame({"who": who_code, "value": codes})
        seen = seen[np.array([*numbered, False])[codes]].drop_duplicates()
        seen["base"] = [base[v] for v in seen["value"]]
        if seen.groupby(["who", "base"]).size().median() > 1:
            texts = [b if n else t for t, b, n in zip(texts, base, numbered, strict=True)]
    values = list(
        dict.fromkeys(t for t, m in zip(texts, major, strict=True) if m and t is not None)
    )
    if not values or len(values) > _MOST_TASKS:
        return None
    if any(_matches(_TASK_CONDITION_VALUE_RE, [v.lower() for v in values])):
        return None
    # each row's task as its position in "values": -1 for none, -2 for a row that gets the task of
    # its neighbours
    position = {v: i for i, v in enumerate(values)}
    row = np.array(
        [
            *(
                position[t] if m and t is not None else -2 if s else -1
                for t, m, s in zip(texts, major, minor, strict=True)
            ),
            -1,
        ]
    )[codes]
    if len(values) > 1:
        runs = _runs(row, who_code).groupby("who")["rows"].mean()
        if runs.median() < _TASK_MIN_TRIALS:
            return None
    out = pd.Series(row, index=task.index, dtype=INT64)
    if (row == -2).any():
        known = out.where(row >= 0)
        near = known.groupby(who_code).bfill()
        near = near.fillna(near.groupby(who_code).ffill())
        out = known.where(row != -2, near)
    return pd.Series(
        np.array([*values, None], dtype=object)[
            out.where(row != -1).fillna(-1).to_numpy(dtype=int)
        ],
        index=task.index,
        dtype=STRING,
    )


_LOOP_NUMBER = re.compile(r"[.]thisN$")
_NUMBER_AT_END = re.compile("[_ .-]*[0-9]+$")


def _task_psychopy_loop(df: pd.DataFrame) -> pd.Series:
    """Port of ``.task_psychopy_loop()``: the PsychoPy loop each row was written in.

    The innermost loop (of those whose ``<loop>.thisN`` is filled in the row, the one with the
    fewest rows), without a number at the end of its name ("trials_2" is "trials"); loops that take
    turns count as one, named by the largest. Missing for a row written outside every loop.
    """
    names = _column_names(df)
    loops = [(j, _LOOP_NUMBER.sub("", n)) for j, n in enumerate(names) if _LOOP_NUMBER.search(n)]
    none = pd.Series(pd.NA, index=df.index, dtype=STRING)
    if not loops:
        return none
    filled = [_filled(df.iloc[:, j]) for j, _ in loops]
    loop = np.full(len(df), None, dtype=object)
    for i in sorted(range(len(loops)), key=lambda i: -int(filled[i].sum())):
        loop[filled[i]] = _NUMBER_AT_END.sub("", loops[i][1])
    codes, found = pd.factorize(loop)
    if not len(found):
        return none
    if ".participant" in df.columns:
        who = pd.factorize(df[".participant"].fillna(""))[0]
    else:
        who = np.zeros(len(df), dtype=int)
    runs = _runs(codes, who)
    group = _loops_in_turn(df, codes, runs, int(who.max(initial=0)) + 1)
    size = np.bincount(codes[codes >= 0], minlength=len(found))
    title = {}
    for g in set(group):
        members = [i for i, k in enumerate(group) if k == g]
        title[g] = _name_of_loops([(str(found[i]), int(size[i])) for i in members])
    return pd.Series(
        np.array([*(title[g] for g in group), None], dtype=object)[codes],
        index=df.index,
        dtype=STRING,
    )


def _loops_in_turn(
    df: pd.DataFrame, codes: np.ndarray, runs: pd.DataFrame, n_who: int
) -> list[int]:
    """The group each loop belongs to: loops that take turns (a trial loop and the loop that repeats
    a wrong answer, rating questions after each film clip) are one part.

    Loops that follow each other at least twice per participant on average are put together when
    they record the same response (a column of response times, keys or right answers filled in
    both), or when both run in stretches too short to be a task, as two rating questions that follow
    each clip: a loop of eye-tracker checks between long stretches of trials, with a response of its
    own, is a part of its own.
    """
    n_loops = int(codes.max()) + 1
    group = list(range(n_loops))
    after = runs[["who", "value"]].shift(-1)
    follows = (after["who"] == runs["who"]).to_numpy(dtype=bool)
    if not follows.any():
        return group
    first = runs["value"].to_numpy()[follows]
    second = after["value"].to_numpy()[follows].astype(int)
    pairs, times = np.unique(
        np.c_[np.minimum(first, second), np.maximum(first, second)], axis=0, return_counts=True
    )
    pairs = pairs[times >= 2 * n_who]
    if not len(pairs):
        return group
    names = _column_names(df)
    answers: list[set[int]] = [set() for _ in range(n_loops)]
    is_time = _task_rt_name(names)
    for j, name in enumerate(names):
        if is_time[j] or re.search("[.](corr|keys|resp|response)$", name):
            rows = _filled(df.iloc[:, j]) & (codes >= 0)
            for i in np.unique(codes[rows]):
                answers[i].add(j)
    short = runs.groupby("value")["rows"].median() < _TASK_MIN_TRIALS
    for a, b in pairs:
        if answers[a] & answers[b] or (short[a] and short[b]):
            into, other = group[a], group[b]
            group = [into if g == other else g for g in group]
    return group


def _name_of_loops(loops: Sequence[tuple[str, int]]) -> str:
    """One name for loops (name, number of rows) that are one part: what the names of the large ones
    share, "questions" of "questions1" and "questions2", so that versions of the experiment get one
    name; else that of the largest."""
    largest = max(loops, key=lambda x: x[1])
    big = [name for name, size in loops if size >= largest[1] / 4]
    if len(big) > 1:
        shared = re.sub("[_ .-]*[0-9]*$", "", _common_start(big))
        if len(shared) >= 3:
            return shared
    return largest[0]


# -----------------------------------------------------------------------------
# One file
# -----------------------------------------------------------------------------


def _read_eprime(path: str) -> tuple[pd.DataFrame, str | None] | None:
    """The trials of an E-Prime text export (a block of "Field: value" lines per trial), and the
    name of its experiment."""
    from metacheck.datacheck.behaverse import _bh_parse_eprime

    parsed = _bh_parse_eprime(path)
    trials = parsed["trials"]
    if not trials:
        return None
    fields = dict.fromkeys(name for trial in trials for name in trial)
    df = pd.DataFrame({f: pd.Series([t.get(f) for t in trials], dtype=STRING) for f in fields})
    df["Subject"] = pd.Series(parsed["header"].get("Subject"), index=df.index, dtype=STRING)
    return df, parsed["header"].get("Experiment")


def _one_of_each_name(df: pd.DataFrame) -> pd.DataFrame:
    """The table without a second column of the same name: of these, the one with the most values."""
    if df.columns.is_unique:
        return df
    best: dict[str, int] = {}
    for j, name in enumerate(df.columns):
        if name not in best or _filled(df.iloc[:, j]).sum() > _filled(df.iloc[:, best[name]]).sum():
            best[name] = j
    return df.iloc[:, sorted(best.values())]


def _task_file_tables(path: str, df: pd.DataFrame | None = None) -> TaskTables | None:
    """Port of ``.task_file_tables()``: the trials of one data file as tables, one per task.

    None for a file that has neither response times nor right and wrong answers, or cannot be read.
    (A file without response times whose answers are all right, or all wrong, is given, though its
    roles name no accuracy: a participant can make no error; ``_task_adopt_correct()`` compares it
    with the other files.) With ``df``, a table of the file that was read already (``_task_file_frames()``), the file is
    not read.
    """
    from metacheck.datacheck._checks_format import _eprime_is_export

    experiment = None
    eprime = df is None and _ext(path) in ("txt", "edat", "edat2") and _eprime_is_export(path)
    if eprime:
        found = _read_eprime(path)
        if found is None:
            return None
        df, experiment = found
    elif df is None:
        df = _task_read_table(path)
    if df is None or not df.size:
        return None
    df = _one_of_each_name(df).reset_index(drop=True)
    df.attrs = {}
    for name in df.columns[[isinstance(t, pd.CategoricalDtype) for t in df.dtypes]]:
        df[name] = df[name].astype(STRING)
    software = "E-Prime" if eprime else _task_software(df)
    roles = _task_roles(df, software)
    if not roles.measured and roles.correct_one_value is None:
        return None
    # a table with a row per participant holds their summaries, not trials
    if roles.per_participant:
        return None
    who = roles[".participant"]
    if who is None and roles[".rt"] is None and software is None and _task_is_survey(df):
        return None
    # (files joined with their headings: a row that repeats the names of the columns is no trial,
    # and its "subject" no participant)
    if who is not None:
        heading = (_task_as_text(df[who]) == who.strip()).fillna(False).to_numpy(dtype=bool)
        if heading.any() and not heading.all():
            df = df[~heading].reset_index(drop=True)
    df = _task_standardise(df, roles)
    if experiment is not None:
        source = "the experiment's name in the E-Prime file"
        return TaskTables(software, roles, {experiment: df}, source)
    return _tasks_of_table(df, roles, software)


def _tasks_of_table(df: pd.DataFrame, roles: TaskRoles, software: str | None) -> TaskTables | None:
    """A table with the standard columns, divided into its tasks.

    A column that names the task, or the part of the study, a row belongs to: one that divides the
    table names the tasks (by its values, with the column's name before a number, and after the name
    of a task column with one value); else a task column with one value names the table's one task.
    """
    candidates = [c for c in df.columns if c.lower() in (*_TASK_TASK_COLS, *_TASK_STAGE_COLS)]
    if software == "PsychoPy":
        df = df.assign(**{".loop": _task_psychopy_loop(df)})
        if df[".loop"].notna().any():
            candidates.append(".loop")
    texts = {c: _task_as_text(df[c]) for c in candidates}
    split = {c: _task_split_values(texts[c], df[".participant"]) for c in candidates}
    n_values = {c: 0 if t is None else int(t.nunique()) for c, t in split.items()}
    # a column of parts that lists phases (learning, test) does not divide the table: the phases
    # belong to one task, and are listed with it (by the column's own values: practice and test
    # are phases too)
    phase_like = [
        c for c in candidates if c.lower() in _TASK_STAGE_COLS and _task_phase_values(texts[c])
    ]
    phases = r_sorted(texts[phase_like[0]].dropna().unique().tolist()) if phase_like else []
    one = next((c for c in candidates if n_values[c] == 1 and c.lower() in _TASK_TASK_COLS), None)
    several = next((c for c in candidates if n_values[c] > 1 and c not in phase_like), None)

    def source(column: str) -> str:
        return "PsychoPy's loops" if column == ".loop" else f"the column {column}"

    def parts(task: pd.Series) -> dict[str, pd.DataFrame]:
        # (rows without a task are no trials of any task)
        groups = dict(iter(df.groupby(task.to_numpy(dtype=object), sort=False)))
        return {name: groups[name].reset_index(drop=True) for name in r_sorted(list(groups))}

    if several is not None:
        task = split[several]
        assert task is not None
        given = task.dropna().unique().tolist()
        title = {t: f"{several} {t}" if re.fullmatch("[0-9.]+", t) else t for t in given}
        if one is not None and (named := split[one]) is not None:
            first = named.dropna().iloc[0]
            title = {t: f"{first} {name}" for t, name in title.items()}
        # each part has the columns of its own rows: PsychoPy writes the response time of each
        # routine in that routine's own column
        found = {
            name: _task_part_roles(table, roles, software)
            for name, table in parts(task.map(title)).items()
        }
        kept = {name: part for name, part in found.items() if part is not None}
        if not kept:
            return None
        return TaskTables(
            software,
            roles,
            {name: table for name, (table, _) in kept.items()},
            source(several),
            phases,
            {name: own for name, (_, own) in kept.items()},
        )
    if one is not None and (named := split[one]) is not None:
        return TaskTables(software, roles, parts(named), source(one), phases)
    return TaskTables(software, roles, {"": df}, None, phases)
