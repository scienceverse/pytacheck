"""The tasks a paper names (port of ``R/task-paper.R``).

They are needed for the tasks found in its trial-level files (``_repo_metadata_tasks()``). Few
files carry the name of their task ("exp1", "sbj_03", "data_RT"), while the paper mostly says what
the participants did. Two sources are read from the paper's sentences: the names of the dictionary
of tasks, and the paper's own words before "task" or "paradigm" ("the heart rate discrimination
task"), which also catch tasks the dictionary does not list.
"""

from __future__ import annotations

import functools
import os
import re
from collections.abc import Collection, Iterator, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from metacheck._dtypes import BOOL, INT64, STRING
from metacheck._r.base import r_sort_key
from metacheck._values import as_str, is_missing
from metacheck.datacheck._task_names import _TASK_NAME_NOT_TASKS


def _words(text: str) -> tuple[str, ...]:
    return tuple(text.split())


#: Words that make a phrase the name of a task.
_TASK_WORDS = ("task", "test", "paradigm", "procedure", "game")
_IS_TASK_WORD = re.compile(rf"(?:{'|'.join(_TASK_WORDS)})s?")
#: Names of the dictionary that end like this are questionnaires, not tasks.
_NOT_A_TASK = re.compile(
    r"(inventory|scales?|questionnaire|profile|index|survey|checklist|interview|battery)$",
    re.IGNORECASE,
)
#: After "task", these make another term ("task load", "task switching").
_NOT_AFTER = (
    "load|switch|difficult|demand|performance|instruction|set\\b|force|order|type|condition|version|"
    "block|rule|goal|relevan|irrelevan|engagement|structure|design|domain|context|completion|"
    "duration|requirement"
)
#: Words that do not belong to the name of a task: the paper's own name for a task is the words
#: between the last of these and "task" ("in the *visual search* task"), so "the same task" and
#: "each participant's task" give none.
_STOP = frozenset(
    _words("""
    the a an this that these those each every both all any no one two three four our their its his
    her your my some either neither whose
    in of on at to for from by with during after before between across within into than as via per
    about over under through without throughout versus vs
    and or but if while when where whether because since although though so then which who what how
    whereas
    is are was were be been being has have had do does did can could may might will would should
    must not they we it he she there here i e g ie eg cf see
    same main current present experimental first second third last final next previous new novel
    whole entire other another different similar single given specific particular respective
    respectively actual original standard classic classical simple complex easy difficult hard
    primary secondary subsequent following above below additional critical key relevant irrelevant
    real online computerized computerised modified adapted typical common various several many such
    only also just used using use performed completed complete perform performing completing based
    called named entitled termed employed established existing identical conventional chosen
    unchosen selected expected separate earlier later familiar everyday well-established challenging
    monotonous underlying perceived initial core non pre post dual multi multiple behavioral
    behavioural cognitive lab laboratory computer participants participant subjects subject children
    adults infants experimenter researcher overall total general short long brief full half low high
    more less most least better worse good poor performance accuracy trial trials block blocks
    session sessions condition conditions study experiment experiments phase data time times
    instruction instructions irrespective regardless training practice unrelated related concurrent
    demanding interest switching on-task off-task off task-based taskbased task tasks test tests
    explicit implicit direct indirect self own repeat partial external internal visual auditory
    verbal perceptual motor manual target distractor filler control baseline nasa
    """)
)
#: Words between the name of a task and "task" that say they do not belong together.
_FUNCTION_WORDS = _words(
    """
    the a an this that these those each every both all any no our their its his her
    in of on at to for from by with during after before between across within into than as via per
    about over under through without throughout versus vs and or but if while when where whether
    because since although though so then which who what how whereas
    is are was were be been being has have had do does did can could may might will would should must
    not they we it he she
    """
)
#: Words in the names of files that stand for a participant or a measure. They are no initials of a
#: task ("rt_data.csv" is no "risk taking task", "vp01.csv" no "visual probe task").
_NOT_INITIALS = frozenset(
    _words("rt rts acc id ids pp ppt vp vpn sj sn ss sub exp raw all csv tsv txt dat log")
)

_NOT_WORD = re.compile(r"[^a-z0-9]+")
_ACRONYM = re.compile(r"\s*\([^)]*\)\s*$")
_DASHES = re.compile("[\u2010-\u2015]")
_NOT_TEXT = re.compile(
    r"(references?|bibliography|acknowledge?ments?|funding|author (note|contributions?)|"
    r"conflicts? of interest|declarations?)"
)
# "task" or "paradigm" after a space, not in "task switching"
_OWN_NAME = re.compile(rf"(?<=\s)(?:task|paradigm)s?(?![^\W\d_]|-)(?!\s+(?:{_NOT_AFTER}))")
# the end of a run of characters that can be a word: letters, digits, and "'/-" inside it
_WORD_END = re.compile(r"[^\W_](?:[^\W_]|['/-])*\Z")
_NUMBER = re.compile(r"[0-9]+")
_DIGITS_AT_END = re.compile(r"[0-9]+$")


def _task_paper_core(name: str) -> tuple[str, ...]:
    """The words of a name, in lower case, without an acronym in brackets after it and without the
    words that make it a task ("task", "tests")."""
    words = _NOT_WORD.split(_ACRONYM.sub("", name).lower())
    return tuple(w for w in words if w and not _IS_TASK_WORD.fullmatch(w))


def _task_paper_sentences(paper: Any) -> list[str]:
    """The sentences of *paper*, without the reference list and the like."""
    text = getattr(paper, "text", None)
    if not isinstance(text, pd.DataFrame) or text.empty:
        return []
    sentences = [as_str(s) or "" for s in text["text"].tolist()]
    section = getattr(paper, "section", None)
    if (
        not isinstance(section, pd.DataFrame)
        or not {"header", "section_id"} <= set(section.columns)
        or "section_id" not in text.columns
    ):
        return sentences
    left_out = {
        as_str(i)
        for i, header in zip(
            section["section_id"].tolist(), section["header"].tolist(), strict=True
        )
        if _NOT_TEXT.match((as_str(header) or "").strip().lower())
    }
    if not left_out:
        return sentences
    ids = text["section_id"].tolist()
    return [
        s for s, i in zip(sentences, ids, strict=True) if is_missing(i) or as_str(i) not in left_out
    ]


@dataclass(frozen=True)
class _DictionaryTask:
    """A task of the dictionary: its row (from 0), its own words, the longest of them (looked for
    first, as plain text: fast), and the pattern that finds it in a sentence in lower case."""

    row: int
    core: tuple[str, ...]
    longest: str
    pattern: re.Pattern[str]


@functools.lru_cache(maxsize=4)
def _task_paper_index(names: tuple[str, ...]) -> tuple[_DictionaryTask, ...]:
    """The names of the dictionary that are tasks.

    A name is found by its words in order, then a task word ("vigilance" is a task only as
    "vigilance task"), with at most one other word between them ("Stroop colour task", not "encoding
    and test"); a name of three or more words of its own also without a task word after it
    ("sustained attention to response"). Names with the same words are one task: the first without
    a bracket ("Naming tasks", not "naming (covert)"), none when each has one: a "reading task" is
    not said to be the "reading (covert)" or the "reading (overt)" of the dictionary.
    """
    rows: dict[tuple[str, ...], list[int]] = {}
    for row, name in enumerate(names):
        core = _task_paper_core(name)
        if core and not _NOT_A_TASK.search(name) and name.lower() not in _TASK_NAME_NOT_TASKS:
            rows.setdefault(core, []).append(row)
    out = []
    for core, same in rows.items():
        row = next((r for r in same if not _ACRONYM.search(names[r])), same[0])
        if len(same) > 1 and _ACRONYM.search(names[row]):
            continue
        words = "[^a-z0-9]{0,3}".join(core)
        after = (
            rf"s?[^a-z0-9]{{1,3}}(?:(?!(?:{'|'.join(_FUNCTION_WORDS)})[^a-z])[a-z]+[^a-z0-9]{{1,2}})?"
            rf"(?:{'|'.join(_TASK_WORDS)})s?(?![a-z])"
        )
        if len(core) >= 3:
            after = f"(?:{after}|(?![a-z]))"
        pattern = re.compile(rf"(?<![a-z]){words}{after}")
        out.append(_DictionaryTask(row, core, max(core, key=len), pattern))
    return tuple(out)


def _own_names(sentence: str) -> Iterator[str]:
    """The paper's own words before each "task" or "paradigm" of a sentence in lower case.

    Of at most four words, those after the last word that belongs to no name (``_STOP``), or after
    another "paradigm" ("an oddity paradigm task" is the "oddity task").
    """
    for m in _OWN_NAME.finditer(sentence):
        name: list[str] = []
        # (the last four words; no name is longer than 300 characters)
        for word in reversed(sentence[max(0, m.start() - 300) : m.start()].rsplit(None, 4)[-4:]):
            end = _WORD_END.search(word)
            if end is None:
                break
            w = end.group()
            if (
                w in _STOP
                or w in ("paradigm", "paradigms")
                or len(w) < 2
                or _NUMBER.fullmatch(w)
                or w.endswith(("'s", "s'"))
            ):
                break
            name.append(w)
            if end.start() > 0:  # a bracket or a quotation mark before the word
                break
        if name:
            yield " ".join(reversed(name))


def _within_another(core: Collection[str], others: Sequence[Collection[str]]) -> bool:
    return any(set(core) <= set(other) for other in others)


def _task_paper_tasks(paper: Any, dictionary: pd.DataFrame | None = None) -> pd.DataFrame | None:
    """The tasks *paper* names, most named first, or None without sentences.

    Port of ``R/task-paper.R::.task_paper_tasks()``. Columns: ``name``; ``n``, the number of
    sentences that have it; ``listed``, whether it is a name of the dictionary of tasks; ``i``, its
    row there, counted from 1 as in R (missing for a name that is not listed). The paper's own name
    for a task is given as "<words> task". A name whose words are part of a longer name in the same
    sentence is not counted there; an abbreviation ("IB task") counts for the name it is the
    initials of ("inattentional blindness task").
    """
    sentences = [
        _DASHES.sub("-", s.lower()).replace("\u2019", "'") for s in _task_paper_sentences(paper)
    ]
    if not sentences:
        return None
    if dictionary is None:
        from metacheck.datacheck.tasks import tasks

        dictionary = tasks()
    names = tuple(as_str(n) or "" for n in dictionary["name"].tolist())

    # the sentences that have each name of the dictionary
    text = "\n".join(sentences)
    found: list[tuple[_DictionaryTask, set[int]]] = []
    for task in _task_paper_index(names):
        if task.longest in text:
            hits = {
                k
                for k, s in enumerate(sentences)
                if task.longest in s and task.pattern.search(s) is not None
            }
            if hits:
                found.append((task, hits))
    listed: list[tuple[_DictionaryTask, set[int]]] = []
    for task, hits in found:
        longer = [
            h for t, h in found if len(t.core) > len(task.core) and set(task.core) <= set(t.core)
        ]
        hits = hits.difference(*longer)
        if hits:
            listed.append((task, hits))

    # the paper's own words before "task" or "paradigm"; words that a listed name of the paper has
    # are that name
    own: dict[str, set[int]] = {}
    for k, s in enumerate(sentences):
        for name in _own_names(s):
            own.setdefault(name, set()).add(k)
    listed_cores = [task.core for task, _ in listed]
    own = {
        name: own[name]
        for name in sorted(own, key=r_sort_key)
        if (core := _task_paper_core(name)) and not _within_another(core, listed_cores)
    }

    # (name, its sentences, row in the dictionary)
    rows: list[tuple[str, set[int], int | None]] = [
        *((names[task.row], hits, task.row) for task, hits in listed),
        *((f"{name} task", hits, None) for name, hits in own.items()),
    ]
    rows = _count_abbreviations(rows)
    rows.sort(key=lambda r: (-len(r[1]), r[2] is None))
    return pd.DataFrame(
        {
            "name": pd.array([name for name, _, _ in rows], dtype=STRING),
            "n": pd.array([len(hits) for _, hits, _ in rows], dtype=INT64),
            "listed": pd.array([row is not None for _, _, row in rows], dtype=BOOL),
            "i": pd.array([pd.NA if row is None else row + 1 for _, _, row in rows], dtype=INT64),
        }
    )


def _count_abbreviations(
    rows: list[tuple[str, set[int], int | None]],
) -> list[tuple[str, set[int], int | None]]:
    """The names, with the sentences of an abbreviation ("ib task") given to the name of two or more
    words it is the initials of, a listed one first, then the one named most."""
    cores = [_task_paper_core(name) for name, _, _ in rows]
    by_initials: dict[str, list[int]] = {}
    for k, core in enumerate(cores):
        if len(core) >= 2:
            by_initials.setdefault("".join(w[0] for w in core), []).append(k)
    hits = [set(h) for _, h, _ in rows]
    for k, core in enumerate(cores):
        if rows[k][2] is not None or len(core) != 1 or not 2 <= len(core[0]) <= 5:
            continue
        full = by_initials.get(core[0])
        if full:
            best = min(full, key=lambda j: (rows[j][2] is None, -len(hits[j])))
            hits[best] |= hits[k]
            hits[k] = set()
    return [(name, h, row) for (name, _, row), h in zip(rows, hits, strict=True) if h]


def _task_paper_main(
    paper_tasks: pd.DataFrame | None, min_n: float = 3, ratio: float = 2
) -> pd.Series | None:
    """The row of the one task the paper is about, or None when it names none that often, or several.

    Port of ``R/task-paper.R::.task_paper_main()``: the name in at least *min_n* sentences and *ratio*
    times as many as any other task that is not a variant of it (a name with the same words and
    more, or fewer). *paper_tasks* is the result of :func:`_task_paper_tasks`.
    """
    if paper_tasks is None or paper_tasks.empty or paper_tasks["n"].iloc[0] < min_n:
        return None
    first = paper_tasks.iloc[0]
    top = set(_task_paper_core(first["name"]))
    for name, n in zip(
        paper_tasks["name"].tolist()[1:], paper_tasks["n"].tolist()[1:], strict=True
    ):
        core = set(_task_paper_core(name))
        if not (core <= top or top <= core):
            return None if n * ratio > first["n"] else first
    return first


@dataclass(frozen=True)
class _FileWords:
    """The words in the names a task has from its files (see :func:`_task_paper_file_words`)."""

    tokens: frozenset[str]
    joined: str
    names: frozenset[str]


def _task_paper_file_words(name: str | None, files: Sequence[str]) -> _FileWords:
    """The words in a task's name and in the names of its files and of their folders.

    Port of ``R/task-paper.R::.task_paper_file_words()``. In lower case, with words written together
    with capitals set apart ("DFStroop", "StroopTask"). ``tokens`` are the words, ``joined`` the same
    text without anything between the words, ``names`` the words that the names themselves set apart
    with a separator ("ds" in "ds_testblock.csv", not the "op" of "opSpanLong.csv").
    """
    stems = dict.fromkeys(os.path.splitext(os.path.basename(f))[0] for f in files)
    folders = dict.fromkeys(os.path.basename(os.path.dirname(f)) for f in files)
    parts = [*([name] if name else []), *list(stems)[:50], *list(folders)[:20]]

    def words(texts: Sequence[str]) -> frozenset[str]:
        found = {w for t in texts for w in _NOT_WORD.split(t.lower())}
        # (the digits of a participant or a version are no part of a word: "ds2", "corsi01")
        return frozenset((found | {_DIGITS_AT_END.sub("", w) for w in found}) - {""})

    apart = [
        re.sub(r"([a-z])([A-Z])", r"\1 \2", re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", p))
        for p in parts
    ]
    joined = "|".join(_NOT_WORD.sub("", p.lower()) for p in apart)
    return _FileWords(words(apart), joined, words(parts))


def _task_paper_fit(words: _FileWords, name: str) -> int:
    """How many words of its own the task *name* has when files are named after it, else 0.

    Files are named after it when every word is a word in their names ("corsi" in "corsi_task.csv"
    for the "Corsi task"), when its words written together are in them ("visualsearch_p1.csv"), or
    when a word there is its initials, with or without the "t" of "task" ("ds", "MBRT" for "digit
    span task", "mental body rotation task"); initials of two letters only when the name sets them
    apart itself ("ds_testblock.csv", not the "op" of "opSpanLong.csv").
    """
    core = _task_paper_core(name)
    if not core:
        return 0
    if set(core) <= words.tokens and max(map(len, core)) >= 4:
        return len(core)
    if len(core) >= 2:
        together = "".join(core)
        if len(together) >= 6 and together in words.joined:
            return len(core)
        initials = "".join(w[0] for w in core)
        apart = words.names if len(core) == 2 else words.tokens
        if ({initials, f"{initials}t"} - _NOT_INITIALS) & apart:
            return len(core)
    return 0


def _task_paper_match(
    name: str | None, files: Sequence[str], paper_tasks: pd.DataFrame | None, min_n: float = 2
) -> int | None:
    """The position (from 0) in *paper_tasks* of the task the files are named after, or None.

    Port of ``R/task-paper.R::.task_paper_match()`` (see :func:`_task_paper_fit`). The paper's own names
    count from *min_n* sentences. Of several names that fit, the one with the most words, then a
    name of the dictionary, then the one the paper has most.
    """
    if paper_tasks is None or paper_tasks.empty:
        return None
    words = _task_paper_file_words(name, files)
    best: tuple[int, bool, int] = (0, False, 0)
    at: int | None = None
    columns = (paper_tasks[c].tolist() for c in ("name", "n", "listed"))
    for k, (paper_name, n, listed) in enumerate(zip(*columns, strict=True)):
        if listed or n >= min_n:
            fit = (_task_paper_fit(words, paper_name), bool(listed), n)
            if fit[0] and fit > best:
                best, at = fit, k
    return at
