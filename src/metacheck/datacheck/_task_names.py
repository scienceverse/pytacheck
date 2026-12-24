"""The names of tasks and of their files (port of the naming part of ``R/task-stats.R``).

A task has the name its files give it, else what their file names share, else the name of their
folder; the standard name says which task of the dictionary (``tasks()``) that is.
"""

from __future__ import annotations

import functools
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from metacheck._values import as_str

#: Names of the dictionary that are a measure, not a task.
_TASK_NAME_NOT_TASKS = ("reaction time", "video games")

#: A folder that by its name holds a participant's files, or data of any task.
_TASK_FOLDER_NOT_NAME_RE = (
    r"^((sub|subj|subject|s|p|pp|ppt|participant|id|vp)[-_ ]?[0-9a-f]+|[0-9]+|"
    r"(raw|processed|preprocessed|clean|cleaned|derivatives?|source)?[-_ ]?"
    r"(data|files?|results?|output|outputs|csv|beh|behaviou?r(al)?|logs?|analys[ie]s|trials?)"
    r"([-_ ]?(raw|processed|clean|files?))?|"
    # (a stage of the data alone, as a folder raw/ beside the processed data)
    r"raw|processed|preprocessed|clean|cleaned|derivatives?|source|"
    # (an unpacked archive, a repository's own folder, a kind of recording, a stage of the study)
    r".*[.]contents|[.]archive_members|osf[.]io_.*|doi[.]org_.*|eeg|meg|fmri|mri|pilot|main|"
    r"full[-_ ]?dataset|raw[-_ ]?session[-_ ]?data)$"
)

Task = Mapping[str, Any]


def _stem(path: str) -> str:
    """The name of a file without its folder and extension."""
    return re.sub(r"[.][A-Za-z0-9]+$", "", os.path.basename(path))


def _common_start(texts: Sequence[str]) -> str:
    """The characters that all texts start with."""
    first, last = min(texts), max(texts)
    same = (i for i, (a, b) in enumerate(zip(first, last, strict=False)) if a != b)
    return first[: next(same, len(first))]


# -----------------------------------------------------------------------------
# The files of one task
# -----------------------------------------------------------------------------

#: The end of a shared start that is no part of the name: a word for data or a participant, and
#: numbers. The short ones only as a word of their own ("stroop_s01", "stroopS01"): "bias" does not
#: end in the "s" of a subject, and "ses" is a session as a whole (R: U300).
_NOT_NAME_END = re.compile(
    r"(?:[_ .-]*(?i:summary|data|results?|subject|participant)"
    r"|(?:^|[_ .-]+|(?<=[0-9]))(?i:raw|sub|ses|pp|s)|(?<=[a-z])(?:Raw|Sub|PP|S))?[_ .0-9-]*$"
)


def _task_name_from_files(paths: Sequence[str]) -> str | None:
    """Port of ``.task_name_from_files()``: what a group of file names has in common, as a name for
    the task they hold.

    The start they share, without the numbers and separators of a participant or a date at its end;
    None when that is shorter than 3 characters. Files named as BIDS names them
    ("sub-01_task-stroop_beh.tsv") give the task they all state.
    """
    if not paths:
        return None
    stems = [_stem(p) for p in paths]
    bids = {m[1] if (m := re.search("(?:^|_)task-([A-Za-z0-9]+)", s)) else None for s in stems}
    if len(bids) == 1 and (task := bids.pop()) is not None:
        return task
    shared = _NOT_NAME_END.sub("", _common_start(stems), count=1)
    return shared if len(shared) >= 3 else None


def _task_program_of(label: str | None, programs: Mapping[str, Task]) -> str | None:
    """Port of ``.task_program_of()``: the path of the PsychoPy program (``programs``, by path) that
    wrote a task with the name ``label``: the one whose experiment name, or file name, is the label
    or begins it ("stroop" for the label "stroop trials"). None when none or more than one fits."""
    if not label:
        return None
    low = label.lower()
    fits = [
        path
        for path, program in programs.items()
        if any(
            low == name or low.startswith(f"{name} ")
            for name in (program["name"].lower(), _stem(path).lower())
        )
    ]
    return fits[0] if len(fits) == 1 else None


_LABEL_VERSION = re.compile(
    r"(^|[_ .-])(list|version|vers|ver|v|cb|order|set|form)[_ .-]?[0-9]+[a-z]?(?=$|[_ .-])",
    re.IGNORECASE,
)


def _task_label_stem(label: str | None) -> str:
    """Port of ``.task_label_stem()``: the name of a task without the counterbalancing list, version,
    order, set or form that the software's name for it can end in or hold.

    "DELONG_LIST_1_random" and "DELONG_LIST_2_random" are one task: "DELONG_random". A number after
    another word stays ("Experiment 1" and "Experiment 2" are two tasks). The name itself when
    nothing else would be left.
    """
    if not label:
        return ""
    return _LABEL_VERSION.sub("", label).lstrip("_ .-") or label


def _task_key_column(column: str | None) -> str:
    """Port of ``.task_key_column()``: a response-time or accuracy column as part of what tells tasks
    apart: without its numbers ("quest1.ACC" as "quest.ACC", "key_resp_2.rt" as "key_resp.rt"; "NA"
    for none)."""
    return "NA" if column is None else re.sub("[_ ]?[0-9]+", "", str(column))


def _task_file_family(path: str, who: str | None = None) -> str:
    """Port of ``.task_file_family()``: the family of a file of trials: its name without its numbers,
    in which the files of one task agree and those of another differ ("stroop_01", "flanker_01").

    With ``who``, the one participant of the file by its table, the participant's own code is left
    out as well: a part of the name that is the code, or that starts with it as a number before at
    most two letters, the initials ("a15j42m6ec7y1k"; "01mg" of participant 1).
    """
    stem = _stem(path).lower()
    who = (who or "").lower()
    if who:
        parts = re.split("([_ .-])", stem)
        own = [part == who for part in parts]
        if re.fullmatch("[0-9]+", who):
            initials = re.compile(f"0*{who.lstrip('0') or '0'}[a-z]{{0,2}}")
            own = [
                o or initials.fullmatch(part) is not None
                for o, part in zip(own, parts, strict=True)
            ]
        if any(own):
            stem = "".join("#" if o else part for o, part in zip(own, parts, strict=True))
        elif len(who) >= 4:
            stem = stem.replace(who, "#")
    # (BIDS names the participant with letters too: "sub-5d87a3c_task-risk_run-1")
    return re.sub("[0-9]+", "#", re.sub("^sub-[a-z0-9]+(?=_)", "sub-#", stem))


_NOT_OWN_WORDS = frozenset(
    [
        "exp",
        "experiment",
        "expt",
        "study",
        "session",
        "sess",
        "part",
        "pilot",
        "main",
        "raw",
        "clean",
        "cleaned",
        "processed",
        "final",
        "data",
        "dat",
        "trials",
        "trial",
        "results",
        "result",
        "all",
        "long",
        "df",
        "task",
        "a",
        "b",
        "c",
        "d",
        "e",
    ]
)


def _task_own_stem(t: Task) -> str:
    """Port of ``.task_own_stem()``: what the study itself calls a task (its name, else the names of
    its files), without numbers and without the words for an experiment, a session or a version of
    the data: the same for the same task run again."""
    own = t.get("name") or _task_name_from_files(t.get("files") or ()) or ""
    words = re.split("[^a-z]+", re.sub("([a-z])([A-Z])", r"\1 \2", own).lower())
    return " ".join(w for w in words if w and w not in _NOT_OWN_WORDS)


def _task_names_from_folders(tasks: Sequence[Task]) -> list[dict[str, Any]]:
    """Port of ``.task_names_from_folders()``: the tasks with a ``name`` for those without one, taken
    from the folder of the task's files.

    That is the part of the path in which the folders of two or more tasks differ while the rest of
    the path is the same. A part that names a participant or data in general, and a part in which
    the files of the task itself differ, is no name.
    """
    out = [dict(t) for t in tasks]
    unnamed = [t for t in out if t.get("name") is None]
    if not unnamed or len(out) < 2:
        return out

    def around(folder: Sequence[str], at: int) -> tuple[int, tuple[str, ...]]:
        """The rest of the path of a folder."""
        return at, (*folder[:at], *folder[at + 1 :])

    beside: dict[tuple[int, tuple[str, ...]], set[str]] = {}
    for t in out:
        folder = os.path.dirname(t["files"][0]).split("/")
        for at, part in enumerate(folder):
            beside.setdefault(around(folder, at), set()).add(part)
    for t in unnamed:
        folders = [f.split("/") for f in dict.fromkeys(os.path.dirname(f) for f in t["files"])]
        # (the positions of its path in which all the files of the task agree)
        steady = [len(set(parts)) == 1 for parts in zip(*folders, strict=False)]
        folder = folders[0]
        for at in reversed(range(len(steady))):
            part = folder[at]
            if (
                steady[at]
                and part  # (files at the top of the deposit are in no folder)
                and not re.search(_TASK_FOLDER_NOT_NAME_RE, part.lower())
                and len(beside[around(folder, at)]) > 1
            ):
                t["name"], t["name_source"] = part, "the name of the folder"
                break
    first = ("name", "name_source")
    return [
        {k: t[k] for k in (*(f for f in first if f in t), *(k for k in t if k not in first))}
        for t in out
    ]


#: The participant in the path of a file named as BIDS has it
#: ("sub-01/ses-1/beh/sub-01_ses-1_task-nback_run-2_events.tsv").
_BIDS_PARTICIPANT = re.compile(r"(?:^|[/_])(sub-[A-Za-z0-9]+)(?=[/_.])")
#: The code of a participant in the name of a file.
_PARTICIPANT_CODE = re.compile(
    r"(?<![a-z0-9])(?:sub|subj|subject|s|p|pp|ppt|participant|id|vp)[-_ ]?[0-9]+[a-z]{0,2}"
    r"(?![a-z0-9])",
    re.IGNORECASE,
)
_PARTICIPANT_FOLDER = re.compile(
    rf"{_PARTICIPANT_CODE.pattern}|sub-[a-z0-9]+|0[0-9]+|[0-9]{{3,}}", re.IGNORECASE
)
#: The same in a path, where a number of a participant ("1001") stands between other parts.
_PARTICIPANT_IN_PATH = re.compile(
    rf"{_PARTICIPANT_CODE.pattern}|(?<![a-z0-9])(?:0[0-9]+|[0-9]{{3,}})(?![a-z0-9])"
)
#: Words for the times at which the same participants are tested.
_OCCASIONS = "ses|sess|session|day|run|visit|wave|week|month|time(?:[_ .-]?point)?|block|phase"
_OCCASION_IN_PATH = re.compile(rf"(?<![a-z0-9])(?:{_OCCASIONS})[-_ ]?[0-9]+(?![a-z0-9])")
#: What can be the number of an occasion after the participant: "1001_s2", "P01_t2", "P01_part2",
#: "S01_2".
_NUMBER_IN_PATH = re.compile(r"(?<![a-z0-9])(?:s|t|p|part)?[-_ ]?[0-9]+(?![a-z0-9])")


def _participant_folder(name: str) -> bool:
    """Whether a folder has the code of a participant as its name ("P01", "sub-01", "0123")."""
    return _PARTICIPANT_FOLDER.fullmatch(name) is not None


def _participant_code(path: str) -> str | None:
    """The code of the participant in the name of a file ("P01_session2.csv"), None when there is
    none or more than one."""
    found = _PARTICIPANT_CODE.findall(_stem(path))
    return found[0].lower() if len(found) == 1 else None


def _participants_of_files(paths: Sequence[str]) -> dict[str, str]:
    """The participant of each file of a task, when the tables of the files do not tell them apart:
    each file is a participant's, unless the paths say that several are of the same (R: U311).

    A file named as BIDS has it is that of its "sub-01". Other files are of the same participant when
    their paths have the code of one and differ only in an occasion: a session, run or block
    ("P01_block1.csv", "P01/block2.csv"), or a number after the code that takes fewer values than
    there are codes ("1001_s1.csv", "1001_s2.csv"). A number of an experiment or a group stays:
    the "s01" of "exp1_s01.csv" and that of "exp2_s01.csv" are two people. There have to be at least
    three participants.
    """
    each = {p: p for p in paths}
    bids = {p: m[1] for p in paths if (m := _BIDS_PARTICIPANT.search(p))}
    if len(bids) == len(each):
        return bids
    folder = len(os.path.commonpath([os.path.dirname(p) for p in paths]))
    codes, numbers, whole, short = set(), set(), {}, {}
    for p in paths:
        text = os.path.join(os.path.dirname(p), _stem(p))[folder:].lower()
        text = _OCCASION_IN_PATH.sub("", text)
        code = _PARTICIPANT_IN_PATH.search(text)
        if code is None:
            return each
        rest = text[code.end() :]
        codes.add(code[0])
        numbers.add(tuple(_NUMBER_IN_PATH.findall(rest)))
        whole[p] = text
        short[p] = text[: code.end()] + _NUMBER_IN_PATH.sub("", rest)
    people = short if len(numbers) < len(codes) else whole
    return (
        {p: t.strip("/_ .-") for p, t in people.items()} if len(set(people.values())) >= 3 else each
    )


# -----------------------------------------------------------------------------
# Standard names
# -----------------------------------------------------------------------------

_GENERIC = frozenset(
    ["task", "test", "paradigm", "procedure", "the", "a", "an", "of", "for", "and", "with", "in"]
)
#: One-word names that no other kind of file would carry: a coined word or a person's name. The
#: other one-word names of the dictionary ("recall test", "fixation task", "Shift Task") are
#: ordinary words in file names, and count only when the paper has the full name.
_COINED = frozenset(("stroop", "simon", "oddball", "cyberball", "fitts"))
#: Other spellings in file names, with the dictionary's name.
_ALIASES = (
    (re.compile("(?<![a-z])flanker"), "Eriksen flanker task"),
    (re.compile("(?<![a-z0-9])[0-9][^a-z0-9]?back(?![a-z])"), "n-back task"),
    (re.compile("nback(?![a-z])|(?<![a-z])n[^a-z0-9]back(?![a-z])"), "n-back task"),
    (re.compile("(?<![a-z])posner"), "Posner cueing task"),
    (re.compile("(?<![a-z])corsi"), "Corsi Blocks"),
)
#: Words in the columns of a task that fit certain tasks (the name of the condition column, its
#: values, the response-time and accuracy columns). They do not name the task by themselves
#: ("congruent" fits a Stroop, a Simon and a flanker task), so the paper decides among them.
_SIGNATURES = (
    (re.compile("non[^a-z]?words?|pseudo[^a-z]?words?|lexicality"), ("lexical decision task",)),
    (
        re.compile("congruen|compatib"),
        (
            "Stroop task",
            "Simon task",
            "Eriksen flanker task",
            "Implicit Association Task",
            "stimulus-response compatibility task",
        ),
    ),
    (re.compile("no[^a-z]?go"), ("go/no-go task", "sustained attention to response task")),
    (re.compile("invalid"), ("Posner cueing task",)),
    (
        re.compile("set[^a-z]?size"),
        ("visual search task", "Change Detection Task", "Sternberg Item Recognition Task"),
    ),
)


@dataclass(frozen=True)
class _NameEntry:
    """A name of the dictionary: its row, its ``words`` without "task", "test" and the like, and the
    pattern that finds them in this order, with or without separators."""

    row: int
    words: tuple[str, ...]
    longest: str
    pattern: re.Pattern[str]


@functools.lru_cache(maxsize=4)
def _task_name_index(names: tuple[str | None, ...]) -> tuple[_NameEntry, ...]:
    """Port of ``.task_name_index()``: the names of the dictionary that can be looked for."""
    out = []
    for row, name in enumerate(names):
        # (an acronym in brackets after the name is not part of it: "Ultimatum Game (UG)")
        plain = re.sub(r"\s*\([^)]*\)\s*$", "", (name or "").lower())
        tokens = [t for t in re.split("[^a-z0-9]+", plain) if t]
        content = [i for i, t in enumerate(tokens) if t not in _GENERIC]
        if not content or (name or "").lower() in _TASK_NAME_NOT_TASKS:
            continue
        *start, last = tokens[content[0] : content[-1] + 1]
        # (a word such as "task" inside the name may be left out: "voluntary task switching")
        parts = [f"(?:{t}[^a-z0-9]*)?" if t in _GENERIC else f"{t}[^a-z0-9]*" for t in start]
        end = "(?![a-z])" if not start and len(last) < 6 else ""
        words = tuple(tokens[i] for i in content)
        pattern = re.compile(f"(?<![a-z]){''.join(parts)}{last}{end}")
        out.append(_NameEntry(row, words, max(words, key=len), pattern))
    return tuple(out)


@functools.lru_cache(maxsize=1024)
def _full_name(name: str) -> re.Pattern[str]:
    """The pattern of a name of the dictionary in running text."""
    from metacheck.modules._codebook import _scale_text_pattern

    return re.compile(_scale_text_pattern(name, None), re.IGNORECASE)


def _entry(dictionary: pd.DataFrame, row: int, confidence: str) -> dict[str, Any]:
    return {
        "standard_name": as_str(dictionary["name"].iloc[row]),
        "atlas_id": as_str(dictionary["atlas_id"].iloc[row]),
        "url": as_str(dictionary["url"].iloc[row]),
        "confidence": confidence,
    }


def _dictionary() -> pd.DataFrame:
    from metacheck.datacheck.tasks import tasks

    return tasks()


def _task_standard_name(
    name: str | None,
    files: Sequence[str],
    paper_text: str = "",
    dictionary: pd.DataFrame | None = None,
) -> dict[str, Any] | None:
    """Port of ``.task_standard_name()``: the entry of the dictionary (``tasks()``) for one task with
    the name ``name`` and the files ``files``, or None.

    The name a task has from its files is what the authors called them ("DFStroop",
    "stroopmaster"); the standard name says which task that is ("Stroop task"). A name of the
    dictionary counts when its words, without "task", "test" and the like, stand in that order in
    the task's name, the names of its files or of their folders, with or without separators
    ("gonogo", "Visual Search", "lexical_decision"). Of several names that fit, the one with the
    most words wins over those whose words are part of it; of several that remain, the one the paper
    has, else the plain name they share when the dictionary has it ("Stroop task" for several kinds
    of Stroop task). Gives ``standard_name``, ``atlas_id``, ``url`` and ``confidence``: "high" when the
    text of the paper has the full name, else "medium".
    """
    dictionary = _dictionary() if dictionary is None else dictionary
    names = [as_str(n) for n in dictionary["name"].tolist()]
    index = {e.row: e for e in _task_name_index(tuple(names))}
    stems = list(dict.fromkeys(_stem(f) for f in files))[:50]
    folders = list(dict.fromkeys(os.path.basename(os.path.dirname(f)) for f in files))[:20]
    text = " | ".join([*([name] if name is not None else []), *stems, *folders])
    # (words written together with capitals are set apart: "DFStroop", "StroopTask")
    text = re.sub("([A-Z]+)([A-Z][a-z])", r"\1 \2", text)
    text = re.sub("([a-z])([A-Z])", r"\1 \2", text).lower()

    def in_paper(row: int) -> bool:
        return bool(paper_text) and _full_name(names[row] or "").search(paper_text) is not None

    found = [
        e.row
        for e in index.values()
        if e.longest in text
        and e.pattern.search(text)
        # (a one-word name that is an ordinary word: only with the paper)
        and (len(e.words) > 1 or e.words[0] in _COINED or in_paper(e.row))
    ]
    row_of = {(n or "").lower(): row for row, n in reversed(list(enumerate(names)))}
    found += [
        row_of[alias.lower()]
        for pattern, alias in _ALIASES
        if alias.lower() in row_of and pattern.search(text)
    ]
    # an acronym of the dictionary as a whole word, when the paper has the full name
    words = set(re.split("[^a-z0-9]+", text))
    found += [
        row
        for row, acronym in enumerate(dictionary["acronym"].tolist())
        if len(short := (as_str(acronym) or "").lower()) >= 3 and short in words and in_paper(row)
    ]
    found = list(dict.fromkeys(found))
    # the more specific name wins over one whose words are part of it
    has = {row: set(index[row].words) if row in index else set() for row in found}
    specific = [
        i
        for i in found
        if not any(j != i and len(has[j]) > len(has[i]) and has[i] <= has[j] for j in found)
    ]
    if len(specific) > 1:
        named = [row for row in specific if in_paper(row)]
        if len(named) != 1:
            # several variants: the plain name they share, when the dictionary has it
            shared = set.intersection(*(has[row] for row in specific))
            named = [e.row for e in index.values() if set(e.words) == shared]
        specific = named
    if len(specific) != 1:
        return None
    return _entry(dictionary, specific[0], "high" if in_paper(specific[0]) else "medium")


def _task_name_from_columns(
    task: Task,
    sentences: Sequence[str],
    dictionary: pd.DataFrame | None = None,
    min_sentences: int = 2,
) -> dict[str, Any] | None:
    """Port of ``.task_name_from_columns()``: the entry of the dictionary for a task whose columns fit
    one or more tasks: the fitting task that most of the ``sentences`` of the paper name, when at
    least ``min_sentences`` do and no other fitting task is named as often; else None. Its confidence
    is "medium"."""
    if not sentences:
        return None
    levels = [c["name"] if isinstance(c, Mapping) else c for c in task.get("conditions") or ()]
    columns = (task.get(f"{role}_column") for role in ("condition", "response_time", "accuracy"))
    condition, *measures = columns
    text = " | ".join(str(t) for t in (condition, *levels, *measures) if t is not None).lower()
    fit = {name.lower() for pattern, names in _SIGNATURES if pattern.search(text) for name in names}
    if not fit:
        return None
    dictionary = _dictionary() if dictionary is None else dictionary
    rows: dict[str, int] = {}
    for row, name in enumerate(as_str(n) or "" for n in dictionary["name"].tolist()):
        if name.lower() in fit:
            rows.setdefault(name, row)
    times = {
        row: sum(_full_name(n).search(s) is not None for s in sentences) for n, row in rows.items()
    }
    most = max(times.values(), default=0)
    top = [row for row, n in times.items() if n == most and n >= min_sentences]
    return _entry(dictionary, top[0], "medium") if len(top) == 1 else None


def _task_standard_names(tasks: Sequence[Task], paper: Any = None) -> list[dict[str, Any]]:
    """Port of ``.task_standard_names()``: the tasks of ``_repo_metadata_tasks()`` with their standard
    names, for those that have one.

    ``standard_name``, ``standard_name_url`` (the task's page in the Cognitive Atlas, when it has
    one) and ``standard_name_confidence`` are from the names of the files, else from the columns
    (``_task_standard_name()``, ``_task_name_from_columns()``). ``paper`` is the paper the files
    belong to, if known. A task whose files are named after one of the tasks of the paper gets that
    one as ``name_in_paper`` (``_task_paper_match()``), and as its standard name with the confidence
    "medium" when the dictionary has it: this is how the tasks of a study with several are told
    apart.

    A task that is still without a name gets the one task the paper names (``_task_paper_main()``),
    with the confidence "low": the files do not say that this task is that one, only the paper says
    that the study is about it. Not when another task of the study has that name: the unnamed one is
    then most likely another task. Nor when several tasks are without a name and the study's own
    names for them differ (``_task_own_stem()``): they are different tasks.
    """
    from metacheck.datacheck.task_paper import (
        _task_paper_main,
        _task_paper_match,
        _task_paper_tasks,
    )
    from metacheck.modules._codebook import _has_text, _paper_hay

    out = [dict(t) for t in tasks]
    if not out:
        return out
    dictionary = _dictionary()
    text = _paper_hay(paper)
    sentences = [as_str(s) or "" for s in paper.text["text"].tolist()] if _has_text(paper) else []
    for t in out:
        found = _task_standard_name(t.get("name"), t["files"], text, dictionary)
        found = found or _task_name_from_columns(t, sentences, dictionary)
        if found is not None:
            t["standard_name"] = found["standard_name"]
            # (a task that is not in the Cognitive Atlas has no page there)
            if found["url"]:
                t["standard_name_url"] = found["url"]
            t["standard_name_confidence"] = found["confidence"]
    if not sentences or all("standard_name" in t for t in out):
        return out
    paper_tasks = _task_paper_tasks(paper, dictionary)

    def name_as(t: dict[str, Any], row: pd.Series, confidence: str) -> None:
        """Give the task the name of the paper, with the confidence of a name of the dictionary."""
        t["name_in_paper"] = row["name"]
        if row["listed"]:
            t["standard_name"] = row["name"]
            if url := as_str(dictionary["url"].iloc[int(row["i"]) - 1]):
                t["standard_name_url"] = url
            t["standard_name_confidence"] = confidence

    for t in out:
        if "standard_name" not in t:
            at = _task_paper_match(t.get("name"), t["files"], paper_tasks)
            if at is not None and paper_tasks is not None:
                name_as(t, paper_tasks.iloc[at], "medium")
    main = _task_paper_main(paper_tasks)
    unnamed = [t for t in out if "standard_name" not in t and "name_in_paper" not in t]
    # several tasks without a name get it only when they are the same task again (the experiments or
    # sessions of a study, whose own names differ in nothing but a number): of 15 different tasks of
    # one study, the paper's one task would name 14 wrongly
    if (
        main is not None
        and not any(main["name"] in (t.get("standard_name"), t.get("name_in_paper")) for t in out)
        and len({_task_own_stem(t) for t in unnamed}) == 1
    ):
        for t in unnamed:
            name_as(t, main, "low")
    return out
