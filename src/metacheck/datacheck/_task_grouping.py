"""The tasks in the data files of a repository (port of ``.repo_metadata_tasks()`` in
``R/task-stats.R``).

Every file that can hold trials is read as tables (``_task_tables``); the tables of one task are put
together by their folder, columns and names; what they hold twice is counted once; and each task is
described from its trials (``_task_stats``).
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import os
import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import pandas as pd

from metacheck._r.base import r_sorted
from metacheck.datacheck._task_files import (
    _TASK_JSON_EXTS,
    _ext,
    _file_size,
    _task_at,
    _task_bind,
    _task_columns_screen,
    _task_file_columns,
    _task_file_frames,
    _task_other_tables,
    _task_psychopy_program,
    _task_read_table,
    _task_session_forms,
)
from metacheck.datacheck._task_names import (
    _OCCASIONS,
    _participant_code,
    _participant_folder,
    _participants_of_files,
    _stem,
    _task_file_family,
    _task_key_column,
    _task_label_stem,
    _task_name_from_files,
    _task_names_from_folders,
    _task_own_stem,
    _task_program_of,
)
from metacheck.datacheck._task_roles import (
    _TASK_CONDITION_NAME_RE,
    _TASK_STD_COLS,
    CodeWords,
    TaskRoles,
    _counts_errors,
    _matches,
    _task_as_correct,
    _task_as_text,
)
from metacheck.datacheck._task_stats import _task_stats
from metacheck.datacheck._task_tables import TaskTables, _phase_name, _task_file_tables
from metacheck.datacheck._task_versions import _task_versions

#: A file or folder that by its name holds no data of participants: simulated or made-up data, what a
#: model predicts, and tables made for a figure. (Not a study of fake news, nor the faux pas test; R:
#: U301.)
_TASK_NOT_DATA_RE = (
    r"(^|[/_. -])(simulated|simulations?|synthetic|fake(?![_ .-]*news)|faux(?![_ .-]*pas)|dummy|"
    r"(model|gam|fit|posterior)[_ -]?predictions?|posteriors?|"
    r"bootstrap(ped)?|permutations?|plot_df)([/_. -]|$)"
)
#: A table of one file that names no participant and was not written by an experiment program is
#: taken as trials from this number of rows: a smaller one is mostly a table of one row per
#: participant, per model or per run (of 27 such tables in 268 labelled studies, 1 held trials).
_TASK_MIN_LONE_ROWS = 250
_SHEET_NUMBER = re.compile(r"(?<=[a-z])[_ ]?[0-9]+$", re.IGNORECASE)
#: The names of a sheet and of a folder of an experiment or a session, not of a participant.
_STUDY_OR_OCCASION = f"exp|expt|experiment|study|{_OCCASIONS}"
_SHEET_OF_SESSION = re.compile(rf"({_STUDY_OR_OCCASION}|part)[_ .-]?[0-9]+", re.IGNORECASE)
_FOLDER_OF_SESSION = re.compile(rf"({_STUDY_OR_OCCASION})[_ .-]?[0-9]+|t[0-9]", re.IGNORECASE)

Folder = str | os.PathLike[str] | Mapping[str, str]
Task = dict[str, Any]
#: What the tables of one task share, as a tuple.
Key = tuple[Any, ...]


@dataclass
class _Trials:
    """One table of trials in a file, and the ``key`` of the task it belongs to.

    ``frame`` is the sheet or data frame that tells the tables of the file apart, ``sheet`` its name
    in the file ("" for a file with one table). The files of one task can differ in the number of
    the object that took the answer ("quest.ACC" and "quest1.ACC") and in the list or version in the
    name the software gives the task, so the key has the names without them.
    """

    table: pd.DataFrame
    file: str
    label: str
    label_source: str | None
    software: str | None
    roles: TaskRoles
    phases: list[str]
    frame: str = ""
    sheet: str = ""
    people: frozenset[str] = frozenset()
    key: Key = ()
    family: str = ""
    family_own: str = ""
    copy_of: _Trials | None = None

    def __post_init__(self) -> None:
        self.people = frozenset(self.table[".participant"].dropna().unique())
        self.key = self.key_with(self.roles[".correct"])
        self.family = _task_file_family(self.file)
        one = next(iter(self.people)) if len(self.people) == 1 else None
        self.family_own = _task_file_family(self.file, one)

    @property
    def folder(self) -> str:
        return os.path.dirname(self.file)

    @property
    def named_by_sheet(self) -> bool:
        """Whether the task has no other name than that of its sheet or data frame."""
        return self.frame != "" and self.label == self.frame

    @property
    def columns(self) -> tuple[str, ...]:
        """The file's own columns."""
        return tuple(c for c in self.table.columns if c not in (*_TASK_STD_COLS, ".loop"))

    def key_with(self, correct: str | None) -> Key:
        rt = _task_key_column(self.roles[".rt"])
        label = _task_label_stem(self.label)
        return (self.folder, rt, _task_key_column(correct), label, self.frame)


# -----------------------------------------------------------------------------
# Reading the files
# -----------------------------------------------------------------------------


class _Reader:
    """Reads the tables of trials of the files ``paths``, which are at ``places`` on disk."""

    def __init__(self, paths: Sequence[str], places: Sequence[str]) -> None:
        from metacheck.datacheck._checks_format import _text_holds_json

        self.paths = paths
        self.places = places
        self.json = _text_holds_json(list(places))
        #: the columns of a file that was read
        self.seen: dict[int, str] = {}
        self._kept: dict[int, list[_Trials]] = {}

    def tables(self, i: int) -> list[_Trials]:
        """The tables of trials in a file, none for a file without."""
        if i not in self._kept:
            self._kept[i] = self._entries(i)
        return self._kept[i]

    def take(self, i: int) -> list[_Trials]:
        """The same, without keeping them."""
        found = self.tables(i)
        self._kept[i] = []
        return found

    def measured(self, i: int) -> bool:
        """Whether a file has response times, or right and wrong answers."""
        return any(r.roles.measured for r in self.tables(i))

    def signature(self, i: int) -> str | None:
        """What files of one kind share: whether they hold trials, and their columns."""
        measured = self.measured(i)
        return f"{measured}\n{self.seen[i]}" if i in self.seen else None

    def _found(self, i: int) -> list[tuple[str | None, TaskTables]]:
        """What the file holds, by sheet or data frame (None for a file of one table)."""
        from metacheck.datacheck._checks_format import _eprime_is_export

        at, ext = self.places[i], _ext(self.paths[i])
        # the sheets of a spreadsheet and the data frames of an R workspace are each a table of
        # their own; another file holds one
        frames = _task_file_frames(at, min_tables=1)
        if frames:
            self.seen[i] = "\n".join("\t".join(map(str, d.columns)) for d in frames.values())
            screened = {f: d for f, d in frames.items() if _task_columns_screen(list(d.columns))}
            tables = {f: _task_file_tables(at, d) for f, d in screened.items()}
            return [(f, t) for f, t in tables.items() if t is not None]
        # (JSON and MATLAB files without a table: no other reader reads them)
        if self.json[i] or ext in (*_TASK_JSON_EXTS, "mat"):
            return []
        whole = None
        if ext in ("txt", "edat", "edat2") and _eprime_is_export(at):
            self.seen[i] = "E-Prime"
        else:
            # (an .rds file is loaded whole to know its columns: it is read once)
            whole = _task_read_table(at) if ext == "rds" else None
            columns = _task_file_columns(at) if whole is None else list(map(str, whole.columns))
            # (an R workspace without columns holds no data frame)
            if columns or ext in ("rdata", "rda"):
                self.seen[i] = "\t".join(columns)
            if not _task_columns_screen(columns):
                return []
        one = _task_file_tables(at, whole)
        return [] if one is None else [(None, one)]

    def _entries(self, i: int) -> list[_Trials]:
        path = self.paths[i]
        try:
            results = self._found(i)
        except Exception:  # a damaged file holds no trials: data_check says it cannot be read
            return []
        spreadsheet = _ext(path).startswith("xls")
        entries = []
        for sheet, found in results:
            for name, table in found.tables.items():
                label, source, frame = name, found.label_source, ""
                # (one table of a file with several is named by its sheet or data frame; one named
                # as its file names no task: one file per participant, "ac1510.xlsx" with the sheet
                # "ac1510")
                if len(results) > 1 and sheet is not None and sheet.lower() != _stem(path).lower():
                    frame = sheet
                    # (PsychoPy saves a workbook with a sheet per loop, and a sheet for each further
                    # time the loop ran: "trials", "trials1", "trials2" are one loop)
                    if spreadsheet and any(
                        re.search(r"[.](rt|corr|keys)_(raw|mean|std)$", str(c))
                        for c in table.columns
                    ):
                        frame = _SHEET_NUMBER.sub("", frame)
                    if not label:
                        label = frame
                        kind = "sheet" if spreadsheet else "data frame in the R file"
                        source = f"the name of the {kind}"
                entries.append(
                    _Trials(
                        table,
                        path,
                        label,
                        source,
                        found.software,
                        found.table_roles.get(name, found.roles),
                        list(found.phases),
                        frame,
                        sheet if sheet is not None and len(results) > 1 else "",
                    )
                )
        return entries


def _without_trials(reader: _Reader, sizes: Sequence[float]) -> set[int]:
    """The files that need not be read, as the data checks treat many files of one kind.

    A sample of each group of similar files is read first, and when the sampled files have the same
    columns and none holds trials, the others are not read (the results of a simulation, thousands
    of files). When the sample holds trials every file is read, as each can be a participant.
    """
    from metacheck.archives.similar_files import _sample_similar_on, _similar_plan

    paths = list(reader.paths)
    if len(paths) < 2 or not _sample_similar_on():
        return set()
    names = [os.path.basename(p) for p in paths]
    listing = pd.DataFrame({"file_name": names, "file_path": paths, "file_size": list(sizes)})
    like = _similar_plan(
        listing, range(len(paths)), lambda rows: [reader.signature(i) for i in rows]
    )
    return {
        i for i, sample in enumerate(like) if sample is not None and not reader.measured(sample)
    }


@dataclass
class _Read:
    """The tables of a repository that were read; the files whose tables were not kept because their
    task had enough rows (as entries without rows); and for each file with another form of its trials
    the paths of those."""

    tables: list[_Trials] = field(default_factory=list)
    dropped: list[_Trials] = field(default_factory=list)
    other_forms: dict[str, list[str]] = field(default_factory=dict)


def _read_files(
    paths: Sequence[str], places: Sequence[str], sizes: Sequence[float], max_rows: float
) -> _Read:
    """The tables of trials of the files.

    The tables of one task are kept until they hold ``max_rows`` rows: 345 simulated data sets of up
    to 500,000 rows took 15 minutes and 28 GB to join, while the largest task of several files in
    268 labelled studies has 240,000 rows.
    """
    out = _Read()
    reader = _Reader(paths, places)
    unread = _without_trials(reader, sizes)
    # another form of a PsychoPy session is read only when the session's own file gives no trials;
    # else it is listed with it
    form_of = _task_session_forms(paths)
    gave: set[int] = set()
    n_rows: Counter[Key] = Counter()
    for i in sorted(range(len(paths)), key=lambda i: form_of[i] is not None):
        if i in unread:
            continue
        session = form_of[i]
        if session is not None and session in gave:
            out.other_forms.setdefault(paths[session], []).append(paths[i])
            continue
        entries = reader.take(i)
        if entries:
            gave.add(i)
        for entry in entries:
            if n_rows[entry.key] >= max_rows:
                entry.table = pd.DataFrame()
                out.dropped.append(entry)
                continue
            n_rows[entry.key] += len(entry.table)
            out.tables.append(entry)
    return out


# -----------------------------------------------------------------------------
# Tables of one task
# -----------------------------------------------------------------------------


def _groups(read: Iterable[_Trials], by: Callable[[_Trials], Any]) -> dict[Any, list[_Trials]]:
    """The tables by what ``by`` gives, in order, without those for which it gives None."""
    out: dict[Any, list[_Trials]] = {}
    for r in read:
        value = by(r)
        if value is not None:
            out.setdefault(value, []).append(r)
    return out


def _task_adopt_correct(read: Sequence[_Trials]) -> list[_Trials]:
    """Port of ``.task_adopt_correct()``: a file whose participant made no error, or only errors, gets
    the accuracy column of the other files of its task. Returns the tables that then have response
    times or right and wrong answers.

    ``_task_roles()`` takes a column as the accuracy column only when the table has both right and
    wrong answers in it, so such a file has none, and would be described as a second task without
    accuracy, or be left out when it has no response times. Its column with one value is taken when
    the key it then has is the key of a table that scores both, in its folder or in two folders
    beside it: with a folder per participant ("sub-01/beh/") its folder has no other table. The same
    goes for a sheet beside a sheet with the same columns (R: U306).
    """

    def beside(folder: str, key: Key) -> list[Key]:
        around = (_around(folder, up) for up in range(4))
        return [(up, a, *key[1:]) for up, a in enumerate(around) if a is not None]

    scored = [r for r in read if r.roles[".correct"] is not None]
    keys = {r.key for r in scored}
    sheets = {(r.file, r.columns, r.roles[".correct"]) for r in scored if r.frame}
    folders: dict[Key, set[str]] = {}
    if len(scored) < len(read):
        for folder, key in {(r.folder, r.key) for r in scored}:
            for place in beside(folder, key):
                folders.setdefault(place, set()).add(folder)
    for r in read:
        name = r.roles.correct_one_value
        if r.roles[".correct"] is not None or name not in r.table.columns:
            continue
        own = r.key_with(name)
        if (
            own in keys
            or (r.frame and (r.file, r.columns, name) in sheets)
            or any(len(folders.get(p, ())) >= 2 for p in beside(r.folder, own))
        ):
            error = _counts_errors(str(name), r.table[name])
            correct = _task_as_correct(r.table[name])
            r.table = r.table.assign(**{".correct": ~correct if error else correct})
            r.roles = r.roles.replace(correct=name)
            r.roles.error = error
            r.key = r.key_with(name)
    return [r for r in read if r.roles.measured]


def _one_each(parts: Iterable[Sequence[_Trials]]) -> bool:
    """Whether most of the parts (folders, sheets) hold one participant."""
    people = [len(frozenset().union(*(r.people for r in part))) for part in parts]
    return bool(np.median(people) <= 1)


class _Moves:
    """Gives tables of one task one key, and remembers which keys they had."""

    def __init__(self) -> None:
        self.new: dict[Key, Key] = {}
        self.moved: set[Key] = set()

    def __call__(self, tables: Sequence[_Trials], key: Key) -> None:
        self.new.update({r.key: key for r in tables})
        self.moved.add(key)
        for r in tables:
            r.key = key

    def now(self, key: Key) -> Key:
        while key in self.new and self.new[key] != key:
            key = self.new[key]
        return key


def _around(folder: str, up: int) -> tuple[str, ...] | None:
    """The path of a folder with the part ``up`` steps from its end left out, also where another part
    repeats it ("sub-19/sub-19.results/"), and an archive of its own per participant."""
    parts = folder.split("/")
    at = len(parts) - 1 - up
    if at < 0:
        return None
    own = parts[at]
    parts[at] = "\x02"
    if len(own) >= 3 and re.search("[0-9]", own):
        parts = [p.replace(own, "\x02") for p in parts]
    return tuple(
        "\x02" if i and parts[i - 1] == ".archive_members" else p for i, p in enumerate(parts)
    )


def _rank_of_folders(names: Sequence[str]) -> int:
    """Whether folders are those of participants by their names: 0 for the codes of participants, 2
    for names of sessions or experiments, 1 for others."""
    if all(map(_participant_folder, names)):
        return 0
    return 2 if all(map(_FOLDER_OF_SESSION.fullmatch, names)) else 1


def _join_folders(read: Sequence[_Trials], move: _Moves) -> None:
    """One folder per participant ("data/01/", "data/02/"): tables that would be one task in one
    folder are one task across folders beside each other, when there are at least three such folders
    and most hold one participant (folders of experiments or sessions hold several).

    The participant's folder can be further up, with the same folders under each ("sub-01/beh/",
    "sub-02/beh/", as BIDS has it; "S1/session1/"): the folders that differ in one part of their
    path, the last part first. Three sessions or tasks of a participant are no three participants
    (R: U310), so folders with the codes of participants come first, and folders of sessions
    or experiments ("ses-02", "exp3") last, and these only when each holds one table.
    """
    for rank, up in itertools.product(range(3), range(4)):

        def across(r: _Trials, up: int = up) -> Key | None:
            around = None if r.key in move.moved else _around(r.folder, up)
            return None if around is None else (around, *r.key[1:])

        for key, tables in _groups(read, across).items():
            folders = _groups(tables, lambda r: r.folder)
            if len(folders) < 3:
                continue
            if rank != _rank_of_folders([f.split("/")[-1 - up] for f in folders]):
                continue
            if rank == 2 and len(folders) < len(tables):
                continue
            if not any(r.people for r in tables):
                # (tables that name no participant: four or more files of a folder whose names,
                # without numbers, are in none of the other folders, or that have the codes of
                # participants (R: U310), are the files of as many participants, and the
                # folder that of an experiment)
                families = {(r.folder, r.family) for r in tables}
                in_folders = Counter(family for _, family in families)
                own = Counter(folder for folder, family in families if in_folders[family] == 1)
                codes = {(r.folder, _participant_code(r.file)) for r in tables}
                coded = Counter(folder for folder, code in codes if code is not None)
                files_of = [max(own[f], coded[f]) for f in folders]
                if np.median([n if n >= 4 else 0 for n in files_of]) > 1:
                    continue
            elif not _one_each(folders.values()):
                continue
            move(tables, key)


def _join_sheets(read: Sequence[_Trials], move: _Moves) -> None:
    """The sheets of a workbook, or the data frames of an R workspace, that are one task."""
    # those that name their task themselves: one per participant is one task
    named = [r for r in read if r.frame and not r.named_by_sheet and r.key[-1] == r.frame]
    for key, tables in _groups(named, lambda r: r.key[:-1]).items():
        sheets = _groups(tables, lambda r: (r.file, r.frame))
        if len(sheets) >= 3 and _one_each(sheets.values()):
            move(tables, key)
    # at least five with the same columns, each named with a number or code ("001DAT", "P12") and
    # none after an experiment or session, are one task, which the file names; each is a
    # participant's when it names none
    for tables in _groups(
        read, lambda r: (r.file, r.columns) if r.named_by_sheet else None
    ).values():
        names = {r.frame for r in tables}
        if (
            len(names) >= 5
            and all(re.search("[0-9]", n) for n in names)
            and not any(_SHEET_OF_SESSION.fullmatch(n) for n in names)
        ):
            move(tables, (*tables[0].key[:3], "sheets"))
            for r in tables:
                r.label = ""
                if not r.people:
                    r.table = r.table.assign(**{".participant": f"{r.file}: {r.frame}"})
                    r.people = frozenset((f"{r.file}: {r.frame}",))
    # those named after the phases of a task ("learning", "relearning", "test") with the same
    # response-time column are one task, with its phases listed
    phases = (r for r in read if r.named_by_sheet and _phase_name(r.frame))
    for (file, rt), tables in _groups(
        phases, lambda r: (r.file, _task_key_column(r.roles[".rt"]))
    ).items():
        if len({r.frame for r in tables}) >= 2:
            move(tables, (file, rt, "phases"))
            for r in tables:
                r.phases = list(dict.fromkeys((*r.phases, r.frame)))
                r.label = ""


def _split_families(read: Sequence[_Trials]) -> None:
    """A few families of file names in one folder are different tasks; as many families as files are
    the participants' own file names.

    Files that name their task themselves, as PsychoPy's do with the name of the experiment, are one
    task whatever they are called.
    """
    for key, tables in _groups(read, lambda r: r.key).items():
        if all(
            r.label and not (r.label_source or "").startswith("the name of the ") for r in tables
        ):
            continue
        # (without the participants' own codes when the names then fall into fewer families)
        if len({r.family_own for r in tables}) < len({r.family for r in tables}):
            for r in tables:
                r.family = r.family_own
        if 1 < len({r.family for r in tables}) <= max(3, len(tables) / 2):
            for r in tables:
                r.key = (key, r.family)


# -----------------------------------------------------------------------------
# What is there twice
# -----------------------------------------------------------------------------


def _task_fingerprint(d: pd.DataFrame) -> tuple[Any, ...]:
    """Port of ``.task_fingerprint()``: what two task tables with the same trials share: the number of
    rows and participants, and the sums of the response times, of their squares and of the right
    answers.

    Two participants with the same sums of their response times and right answers are no copies, so
    the squares count too, and for a table without response times each participant's answers in
    their order, with the conditions (R: U302).
    """
    rt = d[".rt"].dropna().to_numpy(dtype="float64")
    total, squares = (float(f"{x:.10g}") for x in (rt.sum(), (rt * rt).sum()))
    people = d[".participant"].nunique(dropna=False)
    out = (len(d), people, total, squares, int(d[".correct"].sum()))
    if total > 0:
        return out
    names = [str(c) for c in d.columns]
    condition = _matches(_TASK_CONDITION_NAME_RE, [n.lower() for n in names])
    d = d.sort_values(".participant", kind="stable")
    answers = pd.DataFrame(
        {
            name: _task_as_text(d[name])
            for name, c in zip(names, condition, strict=True)
            if c or name in (".participant", ".correct", ".response", ".stimulus")
        }
    )
    rows = pd.util.hash_pandas_object(answers, index=False).to_numpy()
    return (*out, hashlib.md5(rows.tobytes(), usedforsecurity=False).hexdigest())


def _same_bytes(places: Mapping[str, str]) -> dict[str, str]:
    """For each file (``places``: the path of each on disk) a text that two files with the same bytes
    share: only files of the same size are read."""
    sizes = {path: _file_size(at) for path, at in places.items()}
    often = Counter(sizes.values())
    out = {}
    for path, at in places.items():
        out[path] = f"{sizes[path]} {path}"
        if often[sizes[path]] > 1:
            with contextlib.suppress(OSError), open(at, "rb") as file:
                out[path] = hashlib.file_digest(file, "md5").hexdigest()
    return out


def _find_copies(read: Sequence[_Trials], places: Mapping[str, str]) -> None:
    """Mark the tables whose trials count once, while their files are listed (``copy_of``).

    A table with the same trials as another of its task (one table saved as .csv and as .rds); also
    the same table in another folder, under another name or with other column names, when it has
    response times: then their sum makes the fingerprint its own; and a table of a file with the
    same bytes as an earlier file (a second download of the project).
    """
    prints = {id(r): _task_fingerprint(r.table) for r in read}
    timed = {id(r): prints[id(r)][2] > 0 for r in read}
    same = _same_bytes({r.file: places[r.file] for r in read})
    for part in (
        lambda r: (r.key, prints[id(r)]),
        lambda r: prints[id(r)] if timed[id(r)] else None,
        lambda r: (same[r.file], r.sheet, r.label),
    ):
        for first, *others in _groups((r for r in read if r.copy_of is None), part).values():
            for r in others:
                r.copy_of = first


def _split_sessions(read: Sequence[_Trials]) -> set[Key]:
    """Files that each hold several participants, the same ones, are sessions or parts of a study,
    each a task of its own, named by its file; the keys of these."""
    sessions: set[Key] = set()
    for key, tables in _groups(read, lambda r: r.key if r.copy_of is None else None).items():
        if len(tables) < 2 or any(len(r.people) < 2 for r in tables):
            continue
        seen = Counter(who for r in tables for who in r.people)
        if np.mean([n > 1 for n in seen.values()]) > 0.5:
            for r in tables:
                r.key = (key, r.file)
                sessions.add(r.key)
    return sessions


def _join_copies(read: Sequence[_Trials], sessions: set[Key]) -> None:
    """Give each copy the key of the table it is a copy of.

    A folder of which at least half of the files are copies of the files of one task is a second
    download of that task: its other files, as of a participant the first download lacks, belong to
    the task too.
    """

    def original(r: _Trials) -> _Trials:
        while r.copy_of is not None:
            r = r.copy_of
        return r

    first = _groups(read, lambda r: r.key)
    new = {id(r): original(r).key for r in read}
    for key, tables in first.items():
        to = {new[id(r)] for r in tables if r.copy_of is not None}
        n_copies = sum(r.copy_of is not None for r in tables)
        if len(to) == 1 and n_copies >= len(tables) / 2 and key not in sessions:
            new.update({id(r): next(iter(to)) for r in tables})
    for r in read:
        r.key = new[id(r)]


# -----------------------------------------------------------------------------
# One task
# -----------------------------------------------------------------------------


@dataclass
class _Described:
    """A task of the repository: its record, and the table it is described from."""

    record: Task
    trials: pd.DataFrame
    roles: TaskRoles
    software: str | None


def _joined(tables: Sequence[_Trials], n_files: int) -> tuple[pd.DataFrame, TaskRoles] | None:
    """The tables of one task as one, each row with its participant, and the roles of its columns;
    None for a small table of one file that names no participant."""
    first = tables[0]
    d = _task_bind([r.table for r in tables])

    def each_row(values: Sequence[str]) -> pd.Series:
        return pd.Series(np.repeat(values, [len(r.table) for r in tables]), dtype="string")

    file = each_row([r.file for r in tables])
    people = frozenset().union(*(r.people for r in tables))
    small = first.software is None and len(d) < _TASK_MIN_LONE_ROWS
    if small and n_files == 1 and len(tables) == 1 and not first.frame and not people:
        return None
    # a file that names no participant, or the same one as every other file, is one participant's
    # file; so is each of 4 or more files that name one participant each when one name is in more
    # than half of them (a number the software fills in when none is given, as OpenSesame's
    # subject_nr)
    by_file = [
        frozenset().union(*(r.people for r in same))
        for same in _groups(tables, lambda r: r.file).values()
    ]
    default = Counter(by_file).most_common(1)[0][1] > len(by_file) / 2
    one_each = n_files >= 4 and all(len(p) == 1 for p in by_file) and default
    roles = first.roles
    who = d[".participant"]
    if not people or (len(tables) > 1 and len(people) == 1) or one_each:
        participant = _participants_of_files([r.file for r in tables])
        who = each_row([participant[r.file] for r in tables])
        roles = roles.replace(participant=None)
    return d.assign(**{".file": file, ".participant": who.fillna("unknown")}), roles


def _describe(
    tables: Sequence[_Trials],
    files: list[str],
    not_read: list[str],
    other_forms: list[str],
    is_session: bool,
    programs: Mapping[str, Task],
    code_words: CodeWords,
) -> _Described | None:
    """The task that the tables hold, or None when they hold no trials (``_task_stats()``)."""
    joined = _joined(tables, len(files))
    if joined is None:
        return None
    d, roles = joined
    first = tables[0]
    # the program that wrote the task: the columns of its conditions are names the authors use, and
    # what the task is divided by
    program = _task_program_of(first.label, programs) if first.software == "PsychoPy" else None
    if program is not None:
        variables = programs[program]["loops"]["variables"].dropna()
        declared = {v.lower() for text in variables for v in text.split("\t") if v}
        code_words = CodeWords(code_words.words | declared, code_words.groupings | declared)
    stats = _task_stats(d, roles, first.software, code_words)
    if stats is None:
        return None
    label = first.label
    # (tables whose names differ in their list or version: the name they share)
    if len({r.label for r in tables}) > 1:
        label = _task_label_stem(label)
    name: str | None = label
    source = first.label_source
    if not name:
        name = _stem(files[0]) if is_session else _task_name_from_files(files)
        source = None if name is None else "the names of the files"
    record = {
        "name": name,
        "name_source": source,
        "software": first.software,
        "program": program,
        "files": [*files, *not_read, *other_forms],
        "files_read": len(files) if not_read else None,
        "phases": list(dict.fromkeys(p for r in tables for p in r.phases)) or None,
    }
    record = {name: value for name, value in record.items() if value is not None}
    return _Described({**record, **stats}, d, roles, first.software)


# -----------------------------------------------------------------------------
# Versions of a task
# -----------------------------------------------------------------------------


def _add_versions(
    found: list[_Described], of: Sequence[int], also: Sequence[Sequence[int]] = ()
) -> list[_Described]:
    """The tasks that are described, each with the files of the tables that are ``of`` it as its
    ``versions`` (and with those that are the sum of it and other tasks, ``also``)."""
    versions: dict[int, list[str]] = {}
    for i, to in enumerate(of):
        if to != i:
            while of[to] != to:
                to = of[to]
            record = found[i].record
            for j in dict.fromkeys((to, *(j for j, sums in enumerate(also) if i in sums))):
                versions.setdefault(j, []).extend((*record["files"], *record.get("versions", ())))
    for i, files in versions.items():
        record = found[i].record
        # (another table of a file of the task itself is no other file)
        own = set(record["files"])
        files = [f for f in dict.fromkeys((*record.get("versions", ()), *files)) if f not in own]
        if files:
            record["versions"] = files
    return [task for i, task in enumerate(found) if of[i] == i]


def _second_downloads(found: Sequence[_Described], places: Mapping[str, str]) -> list[int]:
    """For each task the position of the task it is a second download of (its own for none): at least
    half of the files of a task with three or more have the same bytes as files of a larger task.

    Of many similar files only some are read, and not the same ones in both folders, so their trials
    cannot be compared.
    """
    in_tasks = Counter(f for task in found for f in dict.fromkeys(task.record["files"]))
    own = [[f for f in dict.fromkeys(t.record["files"]) if in_tasks[f] == 1] for t in found]
    of = list(range(len(found)))
    compared = {i for i in of if 3 <= len(own[i]) <= 5000}
    if len(compared) < 2:
        return of
    same = _same_bytes({f: places[f] for i in compared for f in own[i]})
    holders: dict[str, Counter[int]] = {}
    for i in compared:
        for f in own[i]:
            holders.setdefault(same[f], Counter())[i] += 1
    by_size = sorted(compared, key=lambda i: (-len(own[i]), i))
    rank = {i: r for r, i in enumerate(by_size)}
    for large in by_size:
        if of[large] != large:
            continue
        shared: Counter[int] = Counter()
        for text in {same[f] for f in own[large]}:
            shared.update(holders[text])
        for small, n in shared.items():
            if rank[small] > rank[large] and of[small] == small and n >= len(own[small]) / 2:
                of[small] = large
    return of


# -----------------------------------------------------------------------------
# A repository
# -----------------------------------------------------------------------------


def _repo_metadata_tasks(
    full: Folder,
    paths: Sequence[str | None],
    max_bytes: float = 200 * 1024**2,
    summaries: bool = True,
    max_rows: float = 2e6,
) -> list[Task]:
    """Port of ``.repo_metadata_tasks()``: the tasks in the data files of a repository, one record
    (dict) per task, in the order of the first file of each.

    ``full`` is the folder of the repository (or a mapping of each path to its place on disk), and
    ``paths`` are its files, from its top. A file that can be read as a table and that has a
    response time or an accuracy by the names of its columns is read in full. The files of one task
    are put together: files in the same folder with the same response-time and accuracy columns that
    name the same task, and, when their names fall into a few families ("stroop_01", "flanker_01":
    the names without their numbers), of the same family; and the files of a folder per participant.
    Files that each hold several participants, mostly the same ones (sessions), are separate tasks;
    a file with the same trials as another (a copy in another format) is listed with its task, but
    its trials are not counted again.

    Each task is described by ``_task_stats()``, and is kept when its participants have at least 10
    trials (the median) and its median response time is at most 30 seconds. A record has the task's
    ``name`` and ``name_source`` (the name the files give it, else what their file names share, else
    their folder, else none), the ``software``, the ``program`` (a PsychoPy program of the
    repository), its ``files`` (paths from the top of the folder), its ``phases``, the fields of
    ``_task_stats()``, its ``versions`` (files with the same trials in another version: raw files, a
    processed table, a table after exclusions; the task is described from the one with the most
    rows), and with ``summaries`` the ``summaries`` of the task in the other tables of the
    repository. A field without a value is left out.

    A file larger than ``max_bytes`` is not read. A task of more than ``max_rows`` rows of trials is
    described from the files read until then: ``files`` lists them all and ``files_read`` is the
    number that was read.
    """
    from metacheck.datacheck.files import _READABLE_EXTENSIONS
    from metacheck.datacheck.task_summaries import _task_code_files, _task_code_words

    all_paths = r_sorted(list({p for p in paths if p is not None and p == p}))
    readable = {*_READABLE_EXTENSIONS, "iqdat", "edat", "edat2", *_TASK_JSON_EXTS, "mat"}
    data = [
        p
        for p in all_paths
        # (simulated data and a model's predictions are no data of participants)
        if _ext(p) in readable
        and not re.search(_TASK_NOT_DATA_RE, os.path.join(os.path.dirname(p), _stem(p)).lower())
    ]
    places = dict(zip(data, _task_at(full, data), strict=True))
    sizes = {p: _file_size(at) for p, at in places.items()}
    data = [p for p in data if 0 < sizes[p] <= max_bytes]
    found = _read_files(data, [places[p] for p in data], [sizes[p] for p in data], max_rows)
    read = _task_adopt_correct(found.tables)
    if not read:
        return []

    move = _Moves()
    _join_folders(read, move)
    _join_sheets(read, move)
    _split_families(read)
    keys = {r.key for r in read}
    # (the files whose tables were not kept, by the task they belong to)
    dropped: dict[Key, list[str]] = {}
    for r in found.dropped:
        key = move.now(r.key)
        own = (k for k in ((key, r.family), (key, r.family_own)) if k in keys)
        dropped.setdefault(next(own, key), []).append(r.file)
    _find_copies(read, places)
    sessions = _split_sessions(read)
    _join_copies(read, sessions)

    # the names the authors' scripts use: a column they name is a condition
    code_paths = _task_code_files(full, all_paths)
    code_words = _task_code_words(code_paths)
    # the PsychoPy programs of the repository, by their paths
    psyexp = [p for p in all_paths if _ext(p) == "psyexp"]
    declared = {
        p: _task_psychopy_program(at) for p, at in zip(psyexp, _task_at(full, psyexp), strict=True)
    }
    programs = {p: program for p, program in declared.items() if program is not None}

    tasks: list[_Described] = []
    for key, tables in _groups(read, lambda r: r.key).items():
        files = list(dict.fromkeys(r.file for r in tables))
        not_read = [f for f in dict.fromkeys(dropped.get(key, ())) if f not in set(files)]
        forms = [form for f in files for form in found.other_forms.get(f, ())]
        task = _describe(
            [r for r in tables if r.copy_of is None],
            files,
            not_read,
            r_sorted(forms),
            key in sessions,
            programs,
            code_words,
        )
        if task is not None:
            tasks.append(task)
    named = _task_names_from_folders([t.record for t in tasks])
    for task, record in zip(tasks, named, strict=True):
        task.record = record
    if len(tasks) > 1:
        tasks = _add_versions(tasks, _second_downloads(tasks, places))
    if len(tasks) > 1:
        versions = _task_versions(
            [t.trials for t in tasks], [_task_own_stem(t.record) for t in tasks]
        )
        tasks = _add_versions(tasks, *versions)
    if summaries and tasks:
        _add_summaries(tasks, full, all_paths, code_paths, code_words)
    return [t.record for t in tasks]


def _add_summaries(
    tasks: Sequence[_Described],
    full: Folder,
    paths: Sequence[str],
    code_paths: Sequence[str],
    code_words: CodeWords,
) -> None:
    """Add the summaries of the tasks in the repository's other tables (a table of summaries has
    response-time columns too)."""
    from metacheck.datacheck.task_summaries import _task_code_bounds, _task_summaries

    others = _task_other_tables(full, paths, {f for t in tasks for f in t.record["files"]})
    if not others:
        return
    rt_names = list(dict.fromkeys(t.roles[".rt"] for t in tasks))
    code = _task_code_bounds(code_paths, rt_names, words=code_words)
    cache: dict[Any, Any] = {}
    for t in tasks:
        summaries = _task_summaries(t.trials, t.roles, t.software, others, code, cache)
        if summaries:
            t.record["summaries"] = summaries
