"""Tables that hold the same trials (port of ``.task_versions()`` in ``R/task-stats.R``)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

#: In this share of the values two tables with the same trials agree.
_MIN_SHARE = 0.8
#: Fewer trials than this are not compared.
_MIN_TRIALS = 20
#: The fewest different response times of a participant that is looked for under another name.
_MIN_VALUES = 10


class TaskVersions(NamedTuple):
    """Which of several tables hold the same trials as another.

    ``of``: for each table the position of the table that describes it, its own when it is no
    version. ``also``: for each table the positions of tables that are the sum of it and others.
    """

    of: list[int]
    also: list[list[int]]


def _codes(values: Any) -> np.ndarray:
    return np.asarray(pd.factorize(values)[0], dtype=np.int64)


def _pairs(first: np.ndarray, second: np.ndarray) -> np.ndarray:
    """One number for each pair of two numbers."""
    return _codes(first * (int(second.max(initial=0)) + 1) + second)


def _six_digits(ms: np.ndarray) -> np.ndarray:
    """Numbers above 0 with 6 digits, as whole numbers that are equal when those are."""
    power = np.floor(np.log10(ms))
    digits = np.round(ms / 10.0 ** (power - 5))
    # (999999.7 is 1000000)
    power, digits = np.where(digits >= 1e6, (power + 1, digits / 10), (power, digits))
    codes: np.ndarray = (digits + power * 1e7).astype(np.int64)
    return codes


def _counts(row: np.ndarray, column: np.ndarray, n_rows: int) -> Any:
    """How often each row (a table, a participant) has each value (a column), as a sparse matrix."""
    from scipy.sparse import csr_array

    shape = (n_rows, int(column.max(initial=-1)) + 1)
    return csr_array((np.ones(len(row), dtype=np.int64), (row, column)), shape=shape)


class _Shared:
    """Finds for one of several tables the others that have its values, without a pass over the rows
    of all tables for each of them."""

    def __init__(self, table: np.ndarray, value: np.ndarray, n: int) -> None:
        self.values = _counts(table, value, n)
        self.n_values = np.bincount(table, minlength=n)
        self.tables_with = self.values.T.tocsr()

    def share_in(self, large: int) -> np.ndarray:
        """The share of each table's values that are among those of the table ``large``."""
        there = (self.values[[large]] > 0).astype(np.int64)
        hits = (there @ self.tables_with).toarray().ravel()
        with np.errstate(invalid="ignore"):
            return np.asarray(hits / self.n_values)


class _Times:
    """The response times of several tables (or pairs of them), one after the other: of each its
    table, its participant and its number."""

    def __init__(self, table: np.ndarray, who: np.ndarray, value: np.ndarray, n: int) -> None:
        self.n = n
        self.many = np.bincount(table, minlength=n) >= _MIN_TRIALS
        self.of_same = _Shared(table, _pairs(who, value), n)
        #: the different times of each table
        self.different = (_counts(table, value, n) > 0).astype(np.int64)
        # the different times of each participant of each table; the participants of a table are one
        # after the other, as its rows are
        person = _codes(_pairs(table, who))
        n_people = int(person.max(initial=-1)) + 1
        self.table_of = np.zeros(n_people, dtype=np.int64)
        self.table_of[person] = table
        self.of_person = (_counts(person, value, n_people) > 0).astype(np.int64)
        self.people_with = self.of_person.T.tocsr()
        self.n_different = np.diff(self.of_person.indptr)
        self.compared = self.n_different >= _MIN_VALUES
        self.n_compared = np.bincount(self.table_of[self.compared], minlength=n)

    def held_by(self, large: int, use: np.ndarray) -> np.ndarray:
        """Which of the tables to ``use`` have at least 80% of their times in the table ``large``."""
        use = use & self.many
        if not use.any():
            return use
        held = use & (self.of_same.share_in(large) >= _MIN_SHARE)
        # participants named otherwise, when at least 80% of those of a table have at least 80% of
        # their times in one participant of the large table; first who has them in it under any name
        hits = (self.different[[large]] @ self.people_with).toarray().ravel()
        there = np.flatnonzero(self._enough(hits, self.n_different) & self.compared)
        asked = use & ~held & self._most(there)
        there = there[asked[self.table_of[there]]]
        if len(there):
            first, last = np.searchsorted(self.table_of, [large, large + 1])
            shared = self.of_person[there] @ self.of_person[first:last].T
            most = shared.max(axis=1).toarray().ravel()
            held |= asked & self._most(there[self._enough(most, self.n_different[there])])
        return held

    @staticmethod
    def _enough(found: np.ndarray, of: np.ndarray) -> np.ndarray:
        with np.errstate(invalid="ignore"):
            return np.asarray(found / of >= _MIN_SHARE)

    def _most(self, people: np.ndarray) -> np.ndarray:
        """Of which tables ``people`` are at least 80% of the participants that are compared."""
        return self._enough(np.bincount(self.table_of[people], minlength=self.n), self.n_compared)


class _Tables:
    """The trials of several tables, prepared for finding those that are inside another."""

    def __init__(self, tables: Sequence[pd.DataFrame]) -> None:
        n = len(tables)
        self.n_rows = np.array([len(t) for t in tables])
        everyone = pd.concat([t[".participant"].fillna("") for t in tables])
        table = np.repeat(np.arange(n), self.n_rows)
        who = _codes(everyone)
        times = [t[".rt"].to_numpy(dtype="float64", na_value=np.nan) for t in tables]
        for i, rt in enumerate(times):
            # (in milliseconds: a processed table often has the other unit)
            answered = rt > 0
            if answered.any() and np.median(rt[answered]) < 20:
                times[i] = rt * 1000
        rt = np.concatenate(times)
        ok = rt > 0
        value = _codes(_six_digits(rt[ok]))
        self.single = _Times(table[ok], who[ok], value, n)
        n_timed = np.bincount(table[ok], minlength=n)
        self.timed = n_timed > 0
        # response times that often repeat (seconds with one decimal) are compared as pairs of
        # trials that follow each other: single values would agree by chance
        self.fine = np.diff(self.single.different.indptr) >= 0.3 * np.maximum(n_timed, 1)
        # (the trials of a participant one after the other)
        order = np.lexsort((np.arange(len(value)), who[ok], table[ok]))
        its_table, its_who, value = table[ok][order], who[ok][order], value[order]
        follows = (np.diff(its_table) == 0) & (np.diff(its_who) == 0)
        two = _pairs(value[:-1][follows], value[1:][follows])
        self.double = _Times(its_table[:-1][follows], its_who[:-1][follows], two, n)
        # the number of rows and of right answers of each participant
        correct = np.concatenate([t[".correct"].fillna(False).to_numpy(dtype=bool) for t in tables])
        counts = pd.DataFrame({"table": table, "who": who, "correct": correct})
        marks = counts.groupby(["table", "who"], sort=False)["correct"].agg(["size", "sum"])
        marks = marks.reset_index()
        mark = _codes(pd.MultiIndex.from_frame(marks[["who", "size", "sum"]]))
        self.marks = _Shared(marks["table"].to_numpy(), mark, n)
        self._held: dict[int, np.ndarray] = {}

    def held_by(self, large: int) -> np.ndarray:
        """Which tables that are not larger hold only trials that the table ``large`` has too."""
        if large not in self._held:
            smaller = self.n_rows <= self.n_rows[large]
            if self.timed[large]:
                fine = self.fine & self.fine[large]
                held = self.single.held_by(large, smaller & fine)
                held |= self.double.held_by(large, smaller & ~fine)
            else:
                enough = (self.marks.n_values >= 3) & (self.n_rows >= _MIN_TRIALS)
                held = smaller & enough & ~self.timed
                held &= self.marks.share_in(large) >= _MIN_SHARE
            self._held[large] = held
        return self._held[large]


def _task_versions(ds: Sequence[pd.DataFrame], stems: Sequence[str] | None = None) -> TaskVersions:
    """Port of ``.task_versions()``: which of the task tables ``ds`` (the trials of each task, with the
    standard columns) hold the same trials as a larger one.

    Two tables hold the same trials when at least 80% of the response times of the smaller are in
    the larger for the same participant; or, when the participants are named otherwise (a file per
    participant against a table of all, codes made anonymous), when at least 80% of the
    participants of the smaller have 80% of their response times in one participant of the larger.
    Without response times, two tables hold the same trials when at least 80% of the participants
    of the smaller have the same number of rows and of right answers in the larger.

    A table whose parts are other tables that the same participants did (a file of all tasks beside
    a file per task) is a version of none: its parts stay, and it stays too. With ``stems``, the
    study's own names of the tasks (``_task_own_stem()``): parts that the study names alike are one
    task in several files, and the larger table holds them all; parts with other names are tasks,
    and a larger table that they fill is only their sum: it is a version of each of them.
    """
    n = len(ds)
    of = list(range(n))
    also: list[list[int]] = [[] for _ in ds]
    if n < 2:
        return TaskVersions(of, also)
    tables = _Tables(ds)
    rows = tables.n_rows
    by_size = sorted(range(n), key=lambda i: -rows[i])
    for position, large in enumerate(by_size):
        if of[large] != large:
            continue
        held = tables.held_by(large)
        inside = [i for i in by_size[position + 1 :] if held[i] and of[i] == i]
        # parts that the same participants did are tasks of their own; a part that is itself inside
        # another part, as a table after exclusions inside the table before them, is no part of its
        # own
        parts: list[int] = []
        for small in inside:
            if not any(tables.held_by(p)[small] for p in parts):
                parts.append(small)
        if len(parts) > 1:
            who = pd.concat([ds[p][".participant"].dropna().drop_duplicates() for p in parts])
            alike = (
                stems is not None and len({stems[p] for p in parts}) == 1 and stems[parts[0]] != ""
            )
            if np.mean(who.value_counts() > 1) > 0.5 and not alike:
                share = rows[parts].sum() / rows[large]
                if stems is not None and _MIN_SHARE <= share <= 1 / _MIN_SHARE:
                    of[large] = parts[0]
                    for p in parts:
                        also[p].append(large)
                    for small in set(inside).difference(parts):
                        of[small] = next(p for p in parts if tables.held_by(p)[small])
                continue
        for small in inside:
            of[small] = large
    return TaskVersions(of, also)
