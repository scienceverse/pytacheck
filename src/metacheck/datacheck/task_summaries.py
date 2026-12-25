"""The summary columns of a task, and what the authors' scripts say (port of ``R/task-summaries.R``).

The summary columns of a task are columns of the deposit's other tables, with a row per participant
(or per participant and condition), whose values are the participants' averages of the task's trials
(a mean response time per condition, a proportion correct, a Stroop effect). They are found by
computing each participant's value under many rules (which trials, which exclusion of outlying
response times, which condition) and comparing them with every numeric column of a table that names
the same participants. Authors exclude trials and participants in ways no list of rules covers fully,
so a column is a summary when most participants agree, not all.
"""

from __future__ import annotations

import functools
import hashlib
import itertools
import math
import os
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from metacheck._dtypes import FLOAT64, INT64, STRING, empty_frame
from metacheck._r.base import r_round, r_sort_key, trimws
from metacheck._values import as_str, is_missing
from metacheck.datacheck._task_files import _task_at
from metacheck.datacheck._task_roles import (
    _TASK_PARTICIPANT_NOT_RE,
    _TASK_PARTICIPANT_RE,
    _TASK_STD_COLS,
    CodeWords,
    _task_as_text,
)
from metacheck.datacheck._task_stats import _task_condition_column, _task_trial_rows

# ---------------------------------------------------------------------------
# What the authors' scripts say
# ---------------------------------------------------------------------------

#: Code files whose statements may exclude trials before averaging.
_CODE_EXTS = frozenset(("r", "rmd", "qmd", "py", "ipynb", "sps", "do", "m", "sas", "jl"))

#: Signs that a Python or MATLAB file shows stimuli and collects responses (PsychoPy, pygame,
#: Expyriment, Psychtoolbox, Cogent), that it reads data, and that it computes statistics or draws
#: figures.
_CODE_SHOWS = re.compile(
    r"psychopy|pygame|expyriment|pyglet|opensesame|\bScreen\s*\(\s*'|KbCheck|KbWait|KbName|"
    r"PsychPortAudio|Psychtoolbox|\bcogent\b|Eyelink\s*\(|GetSecs|WaitSecs|\.flip\s*\(|"
    r"waitKeys|getKeys|DrawFormattedText|ShowCursor|HideCursor|visual\.Window",
    re.IGNORECASE | re.ASCII,
)
_CODE_ANALYSES = re.compile(
    r"read_(csv|excel|table|spss|stata|sas|json|pickle|parquet|feather|hdf)|loadtxt|genfromtxt|"
    r"loadmat|\breadtable\b|csvread|xlsread|importdata|dlmread|readmatrix|readcell|textscan|"
    r"\bload\s*\(|\bload\s+[A-Za-z'\"]|glob\.glob|\bdir\s*\(|"
    r"scipy|statsmodels|pingouin|sklearn|seaborn|matplotlib|ttest|anova|fitlme?\b|\bregress\b|"
    r"corrcoef|\bcorr\s*\(|nanmean|\bmean\s*\(|\bstd\s*\(|\bmedian\s*\(|groupby|"
    r"\bplot\s*\(|errorbar|histogram|bootstrp|ranksum|signrank",
    re.IGNORECASE | re.ASCII,
)

# a list in brackets in a statement: at most 2000 characters, brackets in it one level deep
_IN_BRACKETS = r"\((?:[^()]|\([^()]{0,500}\)){0,2000}\)"
#: The places where a script divides its data by a variable: the right side of a formula, group_by()
#: and groupby(), an argument that names groups (by =, within =, between =, x =, fill =, colour =,
#: hue =, index =), the facets of a figure, ddply()'s .( ), and BY in SPSS and Stata.
_GROUPINGS = tuple(
    re.compile(p, re.ASCII)
    for p in (
        r"~[^~\n;#]*",
        rf"group_?by\s*{_IN_BRACKETS}",
        r"\b(?:by|within|between|groupvars|wid|within_vars|index|hue|col|row|x|fill|colou?r|group|linetype|"
        rf"shape|facets?)\s*=\s*(?:c{_IN_BRACKETS}|\[[^\]]{{0,2000}}\]|\.\([^)]{{0,2000}}\)|"
        r"""["'][^"']{0,500}["']|[A-Za-z_.][A-Za-z0-9_.$]*)""",
        rf"facet_(?:wrap|grid)\s*{_IN_BRACKETS}",
        r"\.\([^()]{0,2000}\)",
        r"(?i:\bBY)\s+[A-Za-z_][A-Za-z0-9_ ]*",
    )
)
_CODE_NAME = re.compile(r"[A-Za-z_.][A-Za-z0-9_.]*")
_CODE_QUOTED = re.compile(r"""(["'`])([^"'`\n]{1,80})\1""")


_WHERE = (("number", FLOAT64), ("file", STRING), ("line", INT64), ("kind", STRING))


@dataclass(frozen=True)
class TaskCode:
    """What the authors' scripts say about the trials of the tasks (see :func:`_task_code_bounds`).

    ``bounds`` and ``sd``: the bounds on response times and the numbers of SDs they state;
    ``where``: ``number``, ``file`` and ``line`` of each, and its ``kind`` ("bound" or "sd");
    ``words``: the names the scripts use.
    """

    bounds: tuple[float, ...] = ()
    sd: tuple[float, ...] = ()
    where: pd.DataFrame = field(default_factory=lambda: empty_frame(_WHERE))
    words: CodeWords = field(default_factory=CodeWords)


def _extension(path: str) -> str:
    return os.path.splitext(path)[1][1:].lower()


def _file_size(path: str) -> int:
    """The size of a file, 0 when there is none."""
    try:
        return os.path.getsize(path)
    except OSError:
        return 0


def _task_code_text(path: str) -> list[str]:
    """The lines of a code file (of a notebook, its code cells), none when it cannot be read."""
    from metacheck.codecheck.core import code_read
    from metacheck.datacheck.scale_evidence import _read_ipynb_lines

    try:
        lines = list(code_read(path))
        return _read_ipynb_lines(lines) if _extension(path) == "ipynb" else lines
    except Exception:
        return []


def _task_code_is_experiment(path: str, max_size: float = 3e5) -> bool:
    """Whether a code file is the program that ran the experiment, not a script that analyses data.

    Port of ``R/task-summaries.R::.task_code_is_experiment()``. Experiments are not written in R, SPSS,
    Stata, SAS or Julia, and a notebook is an analysis, so only a Python or MATLAB file can be one: a
    file PsychoPy's Builder wrote, or a file with at least 3 signs that it shows stimuli and collects
    responses and more of those than of signs that it reads data or computes statistics (an analysis
    script reads data; an experiment writes it). The first *max_size* bytes are searched.
    """
    if _extension(path) not in ("py", "m"):
        return False
    try:
        with open(path, "rb") as f:
            text = f.read(int(max_size)).decode("utf-8", "replace")
    except OSError:
        return False
    if "created using PsychoPy" in text[:2000]:
        return True
    shows = sum(1 for _ in _CODE_SHOWS.finditer(text))
    return shows >= 3 and shows > sum(1 for _ in _CODE_ANALYSES.finditer(text))


def _task_code_files(
    full: str | os.PathLike[str] | Mapping[str, str],
    paths: Sequence[str | None],
    max_files: int = 100,
    max_size: float = 2e6,
    max_bytes: float = 1e7,
) -> list[str]:
    """Where the code files in which the authors analyse their data are on disk.

    Port of ``R/task-summaries.R::.task_code_files()``: the files *paths* of the deposit at *full* (see
    ``_task_at()``) in a language of ``_CODE_EXTS`` that are not software of others or installed
    software, not the program that ran the experiment, and not a copy of a file already taken. At most
    *max_files* files of at most *max_size* bytes each and *max_bytes* together, the smallest first:
    one deposit held 113 programs written by PsychoPy, 111 MB that took 7 minutes to search.
    """
    from metacheck.archives.zip_peek import _in_installed_software_folder
    from metacheck.codecheck.core import _is_others_code_path

    code = [p for p in paths if p is not None and _extension(p) in _CODE_EXTS]
    others = zip(_is_others_code_path(code), _in_installed_software_folder(code), strict=True)
    code = [p for p, by_others in zip(code, others, strict=True) if not any(by_others)]
    sizes = [(p, _file_size(p)) for p in _task_at(full, code)]
    out: list[str] = []
    seen: set[str] = set()
    total = 0
    for path, size in sorted(sizes, key=lambda s: s[1]):
        if not 0 < size <= max_size:
            continue
        if len(out) >= max_files or total + size > max_bytes:
            break
        try:
            digest = hashlib.md5(Path(path).read_bytes(), usedforsecurity=False).hexdigest()
        except OSError:
            continue
        if digest in seen:
            continue
        seen.add(digest)
        if not _task_code_is_experiment(path):
            out.append(path)
            total += size
    return out


def _readable(paths: Iterable[str], max_files: int, max_size: float) -> list[str]:
    return [p for p in paths if 0 < _file_size(p) <= max_size][:max_files]


def _task_code_groupings(text: str) -> set[str]:
    """The names by which code divides the data (``_GROUPINGS``), in lower case.

    Port of ``R/task-summaries.R::.task_code_groupings()``: a column the authors compare the trials on is
    a condition of the task (of the columns labelled as a condition in 116 studies with scripts 52%
    were named so, of the other columns 20%; named anywhere in the scripts: 87% and 61%).
    """
    return {
        name.lower()
        for places in _GROUPINGS
        for place in places.finditer(text)
        for name in _CODE_NAME.findall(place.group())
    }


def _task_code_words(
    paths: Sequence[str], max_files: int = 100, max_size: float = 2e6
) -> CodeWords:
    """The names the authors' scripts use, and those they divide the data by.

    Port of ``R/task-summaries.R::.task_code_words()``: every word that can name a variable and every
    short quoted text, in lower case, so that a column the code works with can be recognised
    (:func:`_task_named_in_code`). At most *max_files* files of at most *max_size* bytes are read.
    """
    words: set[str] = set()
    groupings: set[str] = set()
    for path in _readable(paths, max_files, max_size):
        text = "\n".join(_task_code_text(path))
        words.update(w.lower() for w in _CODE_NAME.findall(text))
        words.update(quoted.lower() for _, quoted in _CODE_QUOTED.findall(text))
        groupings |= _task_code_groupings(text)
    return CodeWords(frozenset(words), frozenset(groupings))


def _task_named_in_code(cn: str, words: Collection[str]) -> bool:
    """Whether the scripts (``CodeWords.words`` or ``.groupings``) name a column.

    Port of ``R/task-summaries.R::.task_named_in_code()``: as written, as R writes the name of a column
    it reads ("prime_eval[SubTrial]" as prime_eval.SubTrial.), or with underscores for other signs.
    """
    if not words:
        return False
    in_r = re.sub(r"[^\w.]", ".", cn)
    if not re.match(r"[^\W\d_]|\.(?!\d)", in_r):
        in_r = f"X{in_r}"
    plain = re.sub(r"[^A-Za-z0-9]+", "_", cn)
    return any(form.lower() in words for form in (cn, in_r, plain, plain.rstrip("_")))


_NUMBER = r"-?[0-9]*\.?[0-9]+(?:[eE][+-]?[0-9]+)?"
_RT_NAMES = r"rts?|latenc(?:y|ies)|reaction_?times?|response_?times?|rt_[a-z]+|[a-z]+_rt"
_SAYS_SD = re.compile(r"\bsd\b|\bstd\b|\bSD\b|z_?score|\bz\b|scale\s*\(|stdev|standard", re.ASCII)
_SD_NUMBER = re.compile(r"(?<![A-Za-z0-9_.])[1-4](?:\.[0-9]+)?(?![0-9])")


@functools.lru_cache(maxsize=32)
def _bound_patterns(rt_names: tuple[str, ...], dotted: bool) -> tuple[re.Pattern[str], ...]:
    """The patterns of a statement that names a response time, and of a bound set on one.

    *dotted*: a dot before the name is no part of it (``df.rt`` in Python, not ``mean.rt`` in R).
    """
    names = "|".join([*map(re.escape, rt_names), _RT_NAMES])
    name = rf"(?<![A-Za-z0-9_{'' if dotted else '.'}])(?:{names})(?![A-Za-z0-9_(])"
    comparison = r"(?:<=|>=|<|>)"
    return tuple(
        re.compile(p, re.IGNORECASE | re.ASCII)
        for p in (
            name,
            # rt > 200, d$rt[...] > 200, d["rt"] > 200
            rf"""{name}["'`]?\s*\]{{0,2}}\s*{comparison}\s*({_NUMBER})""",
            rf"({_NUMBER})\s*{comparison}\s*{name}",
            rf"between\s*\(\s*[^,]*(?:{names})[^,]*,\s*({_NUMBER})\s*,\s*({_NUMBER})",
        )
    )


def _task_code_bounds(
    paths: Sequence[str],
    rt_names: Sequence[str | None] = (),
    max_files: int = 100,
    max_size: float = 2e6,
    *,
    words: CodeWords | None = None,
) -> TaskCode:
    """The exclusion bounds the scripts set on the response times (*words* is kept in the result).

    Port of ``R/task-summaries.R::.task_code_bounds()``: numbers compared with a response-time column
    (*rt_names*, the tasks' own, and the usual names: rt, latency, reaction_time ...), as in
    ``rt > 200``, ``RT_sec < 0.05``, ``150 <= rt``, ``between(rt, 200, 3000)``; and numbers from 1.5 to
    4 in a statement about SDs or z scores of them (``abs(z) > 2.5``, ``mean(rt) + 3 * sd(rt)``). At most
    *max_files* files of at most *max_size* bytes are read.
    """
    from metacheck.datacheck.scale_evidence import _code_statements_of

    own = tuple(dict.fromkeys(n for n in rt_names if n is not None))
    rows: list[tuple[float, str, int, str]] = []
    for path in _readable(paths, max_files, max_size):
        ext = _extension(path)
        names_rt, *bounds = _bound_patterns(own, ext in ("py", "ipynb", "m", "jl"))
        for statement in _code_statements_of(_task_code_text(path), ext):
            text, line = statement["text"], statement["line"]
            if _SAYS_SD.search(text) and (names_rt.search(text) or re.search(r"\babs\s*\(", text)):
                sds = [float(n) for n in _SD_NUMBER.findall(text)]
                rows += [(n, path, line, "sd") for n in sds if 1.5 <= n <= 4]
            found = [float(n) for p in bounds for m in p.finditer(text) for n in m.groups()]
            rows += [(n, path, line, "bound") for n in found if n > 0]
    if not rows:
        return TaskCode(words=words or CodeWords())
    where = pd.DataFrame(rows, columns=[name for name, _ in _WHERE]).astype(dict(_WHERE))
    return TaskCode(
        bounds=tuple(dict.fromkeys(n for n, *_, kind in rows if kind == "bound")),
        sd=tuple(dict.fromkeys(n for n, *_, kind in rows if kind == "sd")),
        where=where,
        words=words or CodeWords(),
    )


# ---------------------------------------------------------------------------
# The participants' values under many rules
# ---------------------------------------------------------------------------

#: The exclusions of outlying response times that are tried: a lower bound (ms), an upper bound (ms),
#: and removal beyond a number of SDs of the participant's (or the participant's and condition's)
#: mean.
_RT_LOWER = (0.0, 100.0, 150.0, 200.0, 250.0, 300.0)
_RT_UPPER = (math.inf, 2000.0, 2500.0, 3000.0, 5000.0)
_RT_SD = (2.0, 2.5, 3.0)

#: A column is a summary of a task when at least this share of the participants in both agree, the
#: correlation over them is at least ``_MIN_R`` (trimming a few outlying trials keeps it high; a column
#: that agrees by chance does not), and at least ``_MIN_N`` participants are in both.
_MIN_AGREEMENT = 0.7
_MIN_R = 0.9
_MIN_N = 5


@dataclass(frozen=True)
class _Exclusion:
    """Which trials a rule leaves out: its text, and the numbers a script would state."""

    text: str
    bounds: tuple[float, ...] = ()
    sd: float | None = None


_NONE = _Exclusion("none")
_WITH_UNANSWERED = _Exclusion("none (trials without a response included)")


@dataclass(frozen=True)
class _Rule:
    """How a value of a participant was computed."""

    measure: str
    statistic: str
    trials: str
    condition: str | None
    difference: str | None
    exclusion: _Exclusion


@dataclass(frozen=True)
class _Bank:
    """Each participant's value of the task's trials under every rule: a row of ``values`` per
    participant, a column per rule."""

    values: np.ndarray
    rules: list[_Rule]


@dataclass(frozen=True)
class _Factor:
    """A column that divides the trials: the number of each trial's value in ``labels`` (-1: missing)."""

    name: str
    codes: np.ndarray
    labels: list[str]


def _factor(name: str, x: pd.Series, at_most: float = math.inf) -> _Factor | None:
    """A column as a factor, its values in alphabetical order; None for a column of lists, or of more
    than *at_most* different values (which are not made text)."""
    try:
        codes, values = pd.factorize(x)
    except TypeError:
        return None
    if len(values) > at_most:
        return None
    texts = [None if is_missing(v) else str(v) for v in _task_as_text(pd.Series(values)).tolist()]
    labels = sorted({t for t in texts if t is not None}, key=r_sort_key)
    at = {label: k for k, label in enumerate(labels)}
    # (the last one is for the missing values, whose code is -1)
    recode = np.array([*(-1 if t is None else at[t] for t in texts), -1], dtype=np.int64)
    return _Factor(name, recode[codes], labels)


class _Trials:
    """The test trials of a task as arrays, and the values of its participants over some of them."""

    def __init__(self, t: pd.DataFrame, who: np.ndarray, n_id: int) -> None:
        rt = t[".rt"].to_numpy(dtype=float, na_value=np.nan)
        self.who, self.n_id = who, n_id
        self.answered = rt > 0  # (a missing time is not)
        self.middle = float(np.median(rt[self.answered])) if self.answered.any() else math.nan
        self.seconds = self.middle < 20
        if self.seconds:
            rt = rt * 1000
            self.middle *= 1000
        self.rt = rt
        self.correct = t[".correct"].to_numpy(dtype=float, na_value=np.nan)
        self.has_score = ~np.isnan(self.correct)
        self.scored = bool(self.has_score.any())
        self.right = self.correct == 1

    def sums(self, x: np.ndarray, keep: np.ndarray, factor: _Factor) -> tuple[Any, Any]:
        """Per participant (rows) and value of *factor* (columns; the last for a missing one): the sum
        and the number of *x* over the trials *keep*."""
        n = len(factor.labels) + 1
        cell = self.who[keep] * n + np.where(factor.codes[keep] < 0, n - 1, factor.codes[keep])
        shape = (self.n_id, n)
        return (
            np.bincount(cell, weights=x[keep], minlength=self.n_id * n).reshape(shape),
            np.bincount(cell, minlength=self.n_id * n).reshape(shape),
        )

    def medians(self, keep: np.ndarray, factor: _Factor) -> np.ndarray:
        """The median response time per participant and value of *factor* (as in :meth:`sums`)."""
        n = len(factor.labels) + 1
        cell = self.who[keep] * n + np.where(factor.codes[keep] < 0, n - 1, factor.codes[keep])
        rt = self.rt[keep]
        number = np.bincount(cell, minlength=self.n_id * n)
        out = np.full(self.n_id * n, np.nan)
        some = number > 0
        ordered = rt[np.lexsort((rt, cell))]
        start = (np.cumsum(number) - number)[some]
        number = number[some]
        out[some] = (ordered[start + (number - 1) // 2] + ordered[start + number // 2]) / 2
        return out.reshape(self.n_id, n)

    def within_sd(self, keep: np.ndarray, k: float, group: np.ndarray) -> np.ndarray:
        """The trials *keep* without those beyond *k* SDs of the mean of their group."""
        g, rt = group[keep], self.rt[keep]
        n = np.bincount(g)
        mean = np.bincount(g, weights=rt) / np.maximum(n, 1)
        off = rt - mean[g]
        sd = np.sqrt(np.bincount(g, weights=off**2) / np.maximum(n - 1, 1))
        out = np.zeros(len(keep), dtype=bool)
        # (the small difference: a response time that is the mean of its group but for rounding)
        out[keep] = np.abs(off) <= k * sd[g] + 1e-9 * np.abs(mean[g])
        return out


def _divide(total: np.ndarray, number: np.ndarray) -> np.ndarray:
    """The means, missing where there are no trials."""
    out = np.full(total.shape, np.nan)
    np.divide(total, number, out=out, where=number > 0)
    return out


def _whole(x: np.ndarray) -> np.ndarray:
    """Sums per value of a factor, with the sum over all of them before them, without those of the
    trials that have no value."""
    return np.concatenate([x.sum(axis=1, keepdims=True), x[:, :-1]], axis=1)


def _number_text(x: float) -> str:
    return f"{x:.15g}"


def _exclusions(
    trials: _Trials, condition: _Factor | None, code: TaskCode
) -> Iterator[tuple[_Exclusion, np.ndarray]]:
    """The exclusions of outlying response times that are tried, with the trials each keeps.

    The bounds and SDs of the authors' scripts are tried as well (in seconds when the times are).
    """
    lower, upper, sds = list(_RT_LOWER), list(_RT_UPPER), dict.fromkeys((*_RT_SD, *code.sd))
    if code.bounds and trials.answered.any():
        bounds = sorted(b * 1000 if trials.seconds and b < 20 else b for b in code.bounds)
        lower += [b for b in bounds if b < trials.middle][:4]
        upper += [b for b in bounds if b > trials.middle][:4]
    lower, upper = list(dict.fromkeys(lower)), list(dict.fromkeys(upper))
    for lo, up in itertools.product(lower, upper):
        keep = trials.answered & (trials.rt >= lo) & (trials.rt <= up)
        if lo == 0 and math.isinf(up):
            yield _NONE, keep
            continue
        to = "any" if math.isinf(up) else _number_text(up)
        stated = tuple(b for b in (lo, up) if 0 < b < math.inf)
        yield _Exclusion(f"response times {_number_text(lo)} to {to} ms", stated), keep
    groups = [("", trials.who)]
    if condition is not None:
        n = len(condition.labels) + 1
        groups.append((" and condition's", trials.who * n + condition.codes + 1))
    for lo, k in itertools.product((0.0, 200.0, *lower[len(_RT_LOWER) :]), sds):
        base = trials.answered & (trials.rt >= lo)
        before = f"response times from {_number_text(lo)} ms, then " if lo > 0 else ""
        for whose, group in groups:
            text = f"{before}beyond {_number_text(k)} SD of the participant's{whose} mean removed"
            yield (
                _Exclusion(text, (lo,) if lo > 0 else (), k),
                trials.within_sd(base, k, group),
            )


def _task_summary_bank(
    t: pd.DataFrame,
    who: np.ndarray,
    n_id: int,
    cols: Mapping[str, str | None],
    format: str | None,
    conditions: Sequence[str],
    code: TaskCode,
) -> _Bank:
    """Each participant's value of the test trials *t* under every rule.

    Port of ``R/task-summaries.R::.task_summary_bank()``. *who* is the number of each trial's
    participant, of *n_id*; *conditions* are the condition column and the other factors of the task.
    """
    trials = _Trials(t, who, n_id)
    everything = np.ones(len(t), dtype=bool)
    factors = [f for c in conditions if (f := _factor(c, t[c])) is not None]
    condition = factors[0] if factors else None
    # the 8 levels of the condition with the most trials
    by_level = _Factor("", np.full(len(t), -1), [])
    if condition is not None:
        size = np.bincount(condition.codes[condition.codes >= 0], minlength=len(condition.labels))
        top = np.argsort(-size, kind="stable")[:8]
        recode = np.full(len(condition.labels) + 1, -1)
        recode[top] = np.arange(len(top))
        by_level = _Factor(
            condition.name, recode[condition.codes], [condition.labels[k] for k in top]
        )
    levels = by_level.labels
    subsets = [None, *(f"{by_level.name} == '{level}'" for level in levels)]

    values: list[np.ndarray] = []
    rules: list[_Rule] = []

    def add(
        v: np.ndarray,
        measure: str,
        statistic: str,
        which: str,
        condition: str | None,
        exclusion: _Exclusion,
        difference: str | None = None,
    ) -> None:
        if not np.isnan(v).all():
            values.append(v)
            rules.append(_Rule(measure, statistic, which, condition, difference, exclusion))

    def plain(factor: _Factor) -> tuple[np.ndarray, ...]:
        """Without an exclusion, per participant and value of a factor: the numbers of trials, of
        trials without a response, of trials with a score and of right answers."""
        _, n = trials.sums(trials.rt, everything, factor)
        _, n_answered = trials.sums(trials.rt, trials.answered, factor)
        n_right, n_scored = trials.sums(trials.correct, trials.has_score, factor)
        return n, n - n_answered, n_scored, n_right

    def add_plain(k: int, condition: str | None, n: Any, unanswered: Any, *_: Any) -> None:
        some = n[:, k] > 0
        add(np.where(some, n[:, k], np.nan), "trials", "count", "all", condition, _NONE)
        without = np.where(some, unanswered[:, k], np.nan)
        add(without, "trials without a response", "count", "all", condition, _NONE)

    def add_scores(k: int, condition: str | None, _n: Any, _u: Any, n: Any, right: Any) -> None:
        # (all trials, with or without a response)
        shares = _divide(right[:, k].astype(float), n[:, k])
        add(shares, "accuracy", "proportion", "all", condition, _WITH_UNANSWERED)
        wrong = (n[:, k] - right[:, k]).astype(float)
        add(wrong, "errors", "count", "all", condition, _WITH_UNANSWERED)
        add(
            right[:, k].astype(float),
            "correct answers",
            "count",
            "all",
            condition,
            _WITH_UNANSWERED,
        )

    # for each exclusion the mean response time over all trials and over the correct ones, and the
    # accuracy: in all trials (column 0) and in each level of the condition
    tried = []
    for exclusion, keep in _exclusions(trials, condition, code):
        of = {"all": _divide(*map(_whole, trials.sums(trials.rt, keep, by_level)))}
        accuracy = None
        if trials.scored:
            of["correct"] = _divide(
                *map(_whole, trials.sums(trials.rt, keep & trials.right, by_level))
            )
            scored = keep & trials.has_score
            accuracy = _divide(*map(_whole, trials.sums(trials.correct, scored, by_level)))
        tried.append((exclusion, of, accuracy))
    which_trials = {"all": trials.answered}
    if trials.scored:
        which_trials["correct"] = trials.answered & trials.right
    whole = _Factor("", np.zeros(len(t), dtype=np.int64), [""])
    medians = {
        which: np.hstack(
            [trials.medians(keep, whole)[:, :1], trials.medians(keep, by_level)[:, :-1]]
        )
        for which, keep in which_trials.items()
    }
    counts = [_whole(x) for x in plain(by_level)]
    for s, subset in enumerate(subsets):
        for exclusion, of, accuracy in tried:
            for which, means in of.items():
                add(means[:, s], "response time", "mean", which, subset, exclusion)
            if accuracy is not None:
                add(accuracy[:, s], "accuracy", "proportion", "all", subset, exclusion)
            if exclusion is _NONE:
                for which, middle in medians.items():
                    add(middle[:, s], "response time", "median", which, subset, _NONE)
        if trials.scored:
            add_scores(s, subset, *counts)
        add_plain(s, subset, *counts)

    # the values of the other columns that divide the trials (a second condition, a block, a session),
    # and the cells of two or three of these columns and the condition, without an exclusion or with
    # one that the authors' scripts state
    said = sorted(
        (
            (e, keep)
            for e, keep in _exclusions(trials, condition, code)
            if _task_rule_stated(e, code) > 3
        ),
        key=lambda x: -_task_rule_stated(x[0], code),
    )[:8]
    for cells in _task_summary_cells(t, who, n_id, cols, format, factors, code.words.words):
        counts = list(plain(cells))
        cell_means = {
            which: (_divide(*trials.sums(trials.rt, keep, cells)), trials.medians(keep, cells))
            for which, keep in which_trials.items()
        }
        accuracy = None
        if trials.scored:
            answered = trials.answered & trials.has_score
            accuracy = _divide(*trials.sums(trials.correct, answered, cells))
        for k, cell in enumerate(cells.labels):
            add_plain(k, cell, *counts)
            for which, (mean, middle) in cell_means.items():
                add(mean[:, k], "response time", "mean", which, cell, _NONE)
                add(middle[:, k], "response time", "median", which, cell, _NONE)
            if accuracy is not None:
                add(accuracy[:, k], "accuracy", "proportion", "all", cell, _NONE)
                add_scores(k, cell, *counts)
        for exclusion, keep in said:
            kept_means = {
                which: _divide(*trials.sums(trials.rt, keep & kept, cells))
                for which, kept in which_trials.items()
            }
            if trials.scored:
                accuracy = _divide(*trials.sums(trials.correct, keep & trials.has_score, cells))
            for k, cell in enumerate(cells.labels):
                for which, mean in kept_means.items():
                    add(mean[:, k], "response time", "mean", which, cell, exclusion)
                if accuracy is not None:
                    add(accuracy[:, k], "accuracy", "proportion", "all", cell, exclusion)

    # differences between two conditions
    for a, b in itertools.combinations(range(len(levels[:4])), 2):
        pair = f"{levels[a]} minus {levels[b]}"
        for exclusion, of, accuracy in tried:
            for which, means in of.items():
                off = means[:, a + 1] - means[:, b + 1]
                add(off, "response time", "difference", which, None, exclusion, pair)
            if accuracy is not None and exclusion is _NONE:
                off = accuracy[:, a + 1] - accuracy[:, b + 1]
                add(off, "accuracy", "difference", "all", None, _NONE, pair)
    return _Bank(np.column_stack(values) if values else np.empty((n_id, 0)), rules)


#: A column that divides no trials into groups, by its name: what was answered, when, and by whom.
_NOT_A_GROUP = re.compile(
    r"^rt$|_rt$|^correct|^acc|resp|^key|answer|time|date|onset|duration|latency|"
    r"^trial.?(num|index|n|nr|number|id)?$|^order$|^age$|gender|^sex$|^id$|subject|participant|worker|prolific"
)


def _task_group_columns(
    t: pd.DataFrame,
    who: np.ndarray,
    n_id: int,
    cols: Mapping[str, str | None],
    format: str | None,
    conditions: Collection[str],
    code_words: Collection[str],
    max_cols: int = 5,
) -> list[_Factor]:
    """The columns of the trials, apart from the condition columns, that divide them into groups an
    average can be of.

    Port of ``R/task-summaries.R::.task_group_columns()``: columns with 2 to 12 values in nearly every
    trial, more than one of them for most participants, that are no standard column but the block, no
    column of the software's own, and by their name no answer, time or participant. At most *max_cols*:
    first those the authors' scripts name, then those with fewer values, the block last.
    """
    from metacheck.modules._codebook import _paradata_platform_col

    block = cols.get(".block")
    taken = {c for role, c in cols.items() if role not in (".kind", ".block")}
    taken |= {*_TASK_STD_COLS, ".file", ".loop", *conditions}
    names = [c for c in t.columns if c not in taken and not _NOT_A_GROUP.search(str(c).lower())]
    machinery = _paradata_platform_col(names, (format or "").lower())
    found = []
    for name, by_software in zip(names, machinery, strict=True):
        factor = None if by_software else _factor(name, t[name], 20)
        if factor is None or not 2 <= len(factor.labels) <= 12 or (factor.codes < 0).mean() > 0.1:
            continue
        # (a column with one value per participant divides the participants, not a participant's trials)
        filled = factor.codes >= 0
        pairs = np.unique(who[filled] * len(factor.labels) + factor.codes[filled])
        n_values = np.bincount(pairs // len(factor.labels), minlength=n_id)
        if (n_values > 1).mean() >= 0.5:
            found.append(factor)
    found.sort(
        key=lambda f: (
            not _task_named_in_code(f.name, code_words),
            f.name == block,
            len(f.labels),
        )
    )
    return found[:max_cols]


def _task_summary_cells(
    t: pd.DataFrame,
    who: np.ndarray,
    n_id: int,
    cols: Mapping[str, str | None],
    format: str | None,
    conditions: list[_Factor],
    code_words: Collection[str],
    max_cells: int = 200,
) -> Iterator[_Factor]:
    """The groups of trials an average can be of besides the levels of the condition column.

    Port of ``R/task-summaries.R::.task_summary_cells()``: the values of each other column that divides
    them (*conditions* after the first, then :func:`_task_group_columns`), and the cells of every two of
    the first four and of the first three of these columns and the condition, as factors whose labels
    are texts ("A == 'x' & B == 'y'"). Groups of less than 1% of the trials are left out, and at most
    *max_cells* are given.
    """
    names = [f.name for f in conditions]
    groupers = _task_group_columns(t, who, n_id, cols, format, names, code_words)
    columns = [*conditions, *groupers]
    first = columns[:4]
    sets: list[tuple[_Factor, ...]] = [(f,) for f in columns[len(conditions[:1]) :]]
    if not sets:
        return
    sets += itertools.combinations(first, 2)
    if len(first) >= 3:
        sets.append(tuple(first[:3]))
    left = max_cells
    for factors in sets:
        codes = np.zeros(len(t), dtype=np.int64)
        for f in factors:
            codes = np.where((codes < 0) | (f.codes < 0), -1, codes * len(f.labels) + f.codes)
        # (the labels are in alphabetical order, so the cells are)
        cells, number = np.unique(codes[codes >= 0], return_counts=True)
        cells = cells[number >= 0.01 * len(t)][:left]
        if not len(cells):
            continue
        left -= len(cells)
        labels = []
        for cell in cells.tolist():
            texts = []
            for f in reversed(factors):
                cell, k = divmod(cell, len(f.labels))
                texts.append(f"{f.name} == '{f.labels[k]}'")
            labels.append(" & ".join(reversed(texts)))
        at = np.minimum(np.searchsorted(cells, codes), len(cells) - 1)
        yield _Factor("", np.where(cells[at] == codes, at, -1), labels)
        if left <= 0:
            return


# ---------------------------------------------------------------------------
# The columns of a table that hold these values
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Form:
    """A way a stored value can be written: *plus* + *times* the computed value, for the rules *use*.

    ``tol`` is the small difference that still agrees, per rule, in the form's unit (1 ms, 0.001 s, 0.005
    of a proportion, half a percent or a count).
    """

    name: str
    use: np.ndarray
    plus: float
    times: float
    tol: np.ndarray


def _task_summary_forms(rules: Sequence[_Rule]) -> list[_Form]:
    """As computed, in seconds, as a percentage, as the share of wrong answers (proportion or
    percentage), and with the opposite sign (a difference the other way round), also in seconds or
    as a percentage."""
    time = np.array([r.measure == "response time" for r in rules])
    accuracy = np.array([r.measure == "accuracy" for r in rules])
    share = np.array([r.statistic == "proportion" for r in rules]) & accuracy
    count = np.array([r.statistic == "count" for r in rules])
    difference = np.array([r.statistic == "difference" for r in rules])
    own = np.where(time, 1.0, np.where(count, 0.5, 0.005))
    forms = (
        ("as computed", np.ones(len(rules), dtype=bool), 0.0, 1.0, own),
        ("in seconds", time, 0.0, 0.001, np.full(len(rules), 0.001)),
        ("as a percentage", accuracy, 0.0, 100.0, np.full(len(rules), 0.5)),
        ("as the share of errors", share, 1.0, -1.0, np.full(len(rules), 0.005)),
        ("as the percentage of errors", share, 100.0, -100.0, np.full(len(rules), 0.5)),
        ("with the opposite sign", difference, 0.0, -1.0, own),
        (
            "in seconds, with the opposite sign",
            difference & time, 0.0, -0.001, np.full(len(rules), 0.001),
        ),
        (
            "as a percentage, with the opposite sign",
            difference & accuracy, 0.0, -100.0, np.full(len(rules), 0.5),
        ),
    )  # fmt: skip
    return [
        _Form(name, np.flatnonzero(use), plus, times, tol[use])
        for name, use, plus, times, tol in forms
        if use.any()
    ]


@dataclass(frozen=True)
class _Match:
    """The rule a stored column agrees with best."""

    rule: _Rule
    form: str
    agreement: float
    n: int
    correlation: float


def _half_unit(x: np.ndarray) -> float:
    """The largest difference rounding can have made in the numbers *x*: half a unit of their last
    decimal (of at most six)."""
    small = 1e-9 * float(np.abs(x).max())
    for decimals in range(6):
        if (np.abs(x - np.round(x, decimals)) <= small).all():
            return 0.5 * 10.0**-decimals + small
    return 0.5e-6 + small


def _task_summary_best(
    x: np.ndarray,
    who: np.ndarray,
    means: np.ndarray,
    bank: _Bank,
    forms: list[_Form],
    prefer: np.ndarray,
) -> _Match | None:
    """The best rule for the stored values *x* of a table's rows.

    Port of ``R/task-summaries.R::.task_summary_best()``. *who* is the bank's row of each of them, *means*
    the means of the bank's values over the whole table. None when no rule reaches ``_MIN_AGREEMENT`` and
    ``_MIN_R``. Only rules whose mean is near the column's mean are
    compared row by row (an exclusion of outliers moves a mean little). A stored value agrees within 1%, so
    several rules often agree equally well. Of those, the rules are taken that give the stored values exactly,
    apart from their rounding, for most participants (means over the correct trials are not "all"
    trials, #915, and a script's bound on the times is not about a mean of all of them); of those
    left the one of which the authors' scripts state most (*prefer*, per rule: bounds that remove the
    same trials give the same values), then the closest, then the first.
    """
    ok = ~np.isnan(x) & ~np.isnan(bank.values[who, 0])
    if ok.sum() < _MIN_N:
        return None
    x, who = x[ok], who[ok]
    # (a column without variation, all 1 or all 0, agrees with any ceiling)
    if len(np.unique(np.round(x, 6))) < 3:
        return None
    middle = x.mean()
    rounding = _half_unit(x)
    margin = 0.3 * abs(middle) + 0.5 * x.std(ddof=1)
    best: _Match | None = None
    for form in forms:
        near = np.abs(form.plus + form.times * means[form.use] - middle) <= margin + form.tol
        use, tol = form.use[near], form.tol[near]
        if not len(use):
            continue
        computed = form.plus + form.times * bank.values[np.ix_(who, use)]
        off = np.abs(x[:, None] - computed)
        has = ~np.isnan(off)
        n = has.sum(axis=0)
        agree = (off <= np.maximum(np.abs(x)[:, None] * 0.01, tol)).sum(axis=0)
        enough = (n >= _MIN_N) & (n >= 0.5 * len(x))
        if not enough.any():
            continue
        share = np.where(enough, agree / np.maximum(n, 1), -1.0)
        # (0 for every participant, as the count of trials without a response often is, is within the
        # tolerance of any small number: the values of a rule have to vary with the stored ones)
        agreeing = np.flatnonzero(share >= _MIN_AGREEMENT)
        correlation = np.full(len(share), np.nan)
        correlation[agreeing] = _correlations(x, computed[:, agreeing])
        share[~(correlation >= _MIN_R)] = -1.0
        if share.max() <= (0 if best is None else best.agreement):
            continue
        at = np.flatnonzero(share == share.max())
        exact = (off[:, at] <= rounding).sum(axis=0) / n[at]
        if exact.max() >= _MIN_AGREEMENT:
            at = at[exact == exact.max()]
        at = at[prefer[use[at]] == prefer[use[at]].max()]
        mean_off = np.nansum(off[:, at], axis=0) / n[at]
        # (rules that keep the same trials differ by the precision of a computer only)
        j = int(at[np.flatnonzero(mean_off <= mean_off.min() + 1e-9 * max(1.0, abs(middle)))[0]])
        best = _Match(
            bank.rules[use[j]], form.name, float(share[j]), int(n[j]), float(correlation[j])
        )
    return best


def _correlations(x: np.ndarray, computed: np.ndarray) -> np.ndarray:
    """The correlation of *x* with each column of *computed*, over the rows that have a value; missing
    for a column without variation."""
    has = ~np.isnan(computed)
    n = has.sum(axis=0)
    a = np.where(has, x[:, None], 0.0)
    b = np.where(has, computed, 0.0)
    a = np.where(has, a - a.sum(axis=0) / n, 0.0)
    b = np.where(has, b - b.sum(axis=0) / n, 0.0)
    spread = np.sqrt((a**2).sum(axis=0) * (b**2).sum(axis=0))
    missing = np.full(computed.shape[1], np.nan)
    out: np.ndarray = np.divide((a * b).sum(axis=0), spread, out=missing, where=spread > 0)
    return out


_ID_FILE_EXT = re.compile(r"[.](csv|tsv|txt|xlsx?|iqdat|edat2?|rds|sav|dat|log|json)$")


def _task_id_key(x: Iterable[Any], how: str = "plain") -> list[str | None]:
    """Identifiers of participants made comparable.

    Port of ``R/task-summaries.R::.task_id_key()``. *how*: "plain", in lower case without spaces (a
    file's name without its folder and extension); "digits", only their digits; "number", their first
    number ("sub-01_2020" is 1); without leading zeros.
    """
    out: list[str | None] = []
    for value in x:
        if isinstance(value, float | np.floating) and float(value).is_integer():
            value = int(value)  # 1e5 is the participant "100000"
        key = trimws(as_str(value) or "").lower().rstrip("/").rpartition("/")[2]
        key = _ID_FILE_EXT.sub("", key)
        if how == "digits":
            key = re.sub(r"[^0-9]", "", key)
        elif how == "number":
            number = re.search(r"[0-9]+", key)
            key = number.group() if number else ""
        if how != "plain":
            key = re.sub(r"^0+(?=[0-9])", "", key)
        out.append(key or None)
    return out


@dataclass(frozen=True)
class _Participants:
    """The column of a table that names the task's participants: which participant each row is of
    (-1: none of them), and whether a participant has several rows."""

    column: Any
    at: np.ndarray
    repeated: bool


def _columns(table: pd.DataFrame) -> dict[Any, pd.Series]:
    """The columns of a table by name (the first of several with one name)."""
    out: dict[Any, pd.Series] = {}
    for k, name in enumerate(table.columns):
        out.setdefault(name, table.iloc[:, k])
    return out


def _is_date(x: pd.Series) -> bool:
    return bool(pd.api.types.is_datetime64_any_dtype(x) or pd.api.types.is_timedelta64_dtype(x))


def _column_keys(name: Any, x: pd.Series) -> tuple[bool, np.ndarray, list[Any]] | None:
    """Whether a column has a participant's name, and its values as numbers in a list of the different
    ones; None when it can name no participants.

    A column can by its name, or by values that are nearly all different.
    """
    if _is_date(x) or pd.api.types.is_bool_dtype(x):
        return None
    if pd.api.types.is_numeric_dtype(x):
        numbers = x.to_numpy(dtype=float, na_value=np.nan)
        if (numbers != np.round(numbers))[~np.isnan(numbers)].any():
            return None
    low = str(name).lower()
    named = bool(re.search(_TASK_PARTICIPANT_RE, low)) and not re.search(
        _TASK_PARTICIPANT_NOT_RE, low
    )
    try:
        codes, values = pd.factorize(x)
    except TypeError:  # a column of lists
        return None
    if not named and len(values) + (codes < 0).any() < 0.9 * (codes >= 0).sum():
        return None
    return named, codes, list(values)


def _task_table_participants(
    path: str,
    table: Mapping[Any, pd.Series],
    keys: Mapping[str, list[str | None]],
    cache: dict[Any, Any],
) -> _Participants | None:
    """The column of a table that names the task's participants, and how.

    Most of its values are the task's participants, and they are at least 30% of them; a column
    without a participant's name (row numbers 1 to N) must nearly coincide with them: at least 90% both
    ways. *keys* are the task's participants as :func:`_task_id_key` makes them comparable. *cache* keeps
    those of the tables' columns between calls for the tasks of one deposit.
    """
    best: tuple[float, _Participants] | None = None
    for name, x in table.items():
        if (path, name) not in cache:
            cache[path, name] = _column_keys(name, x)
        if cache[path, name] is None:
            continue
        named, codes, values = cache[path, name]
        for how, ids in keys.items():
            known = {k: i for i, k in enumerate(ids) if k is not None}
            if how != "plain" and len(known) < sum(k is not None for k in ids):
                continue
            if (path, name, how) not in cache:
                cache[path, name, how] = _task_id_key(values, how)
            column = cache[path, name, how]
            # per row: whether it has a key, and which participant that is
            has = np.array([*(k is not None for k in column), False])[codes]
            at = np.array([*(known.get(k, -1) for k in column), -1])[codes]
            n = int(has.sum())
            present = {k for k in column if k is not None}
            if not n or (not named and len(present) < 0.9 * n):
                continue
            share = (at >= 0).sum() / n
            cover = sum(k in present for k in ids) / len(ids)
            if share < 0.5 or cover < 0.3 or (not named and (share < 0.9 or cover < 0.9)):
                continue
            if best is None or share + named > best[0]:
                best = (share + named, _Participants(name, at, len(present) < n))
    return best[1] if best else None


def _numbers(x: pd.Series) -> np.ndarray:
    """The numbers of a column, also of one written as text; an infinite one is missing."""
    if pd.api.types.is_bool_dtype(x):
        return np.full(len(x), np.nan)
    try:
        if not pd.api.types.is_numeric_dtype(x):
            x = pd.to_numeric(x.astype(object), errors="coerce")
        out = x.to_numpy(dtype=float, na_value=np.nan)
    except (TypeError, ValueError):
        return np.full(len(x), np.nan)
    return np.where(np.isfinite(out), out, np.nan)


def _row_groups(
    table: Mapping[Any, pd.Series], participants: _Participants
) -> Iterator[tuple[str | None, np.ndarray]]:
    """The rows of a table a summary column can be about (the numbers of those of the task's
    participants), with the text of the row filter.

    All rows; of a table with several rows per participant those of one value of a column that names
    the conditions of the rows, when no participant has two of them. Of such a column participants
    have at least half of the values (the mean); of a column of measures, a percentage correct with
    seven values in two rows per participant, they have few.
    """
    at = participants.at
    known = at >= 0
    if not participants.repeated:
        yield None, np.flatnonzero(known)
        return
    for name, x in table.items():
        if name == participants.column:
            continue
        factor = _factor(str(name), x, 20)
        if factor is None or (n := len(factor.labels)) < 2:
            continue
        pairs = np.unique((at * n + factor.codes)[known & (factor.codes >= 0)])
        if len(pairs) < 0.5 * n * len(np.unique(pairs // n)):
            continue
        for k in dict.fromkeys(factor.codes[factor.codes >= 0].tolist()):
            rows = np.flatnonzero(known & (factor.codes == k))
            if len(np.unique(at[rows])) == len(rows):
                yield f"{name} == '{factor.labels[k]}'", rows


def _task_rule_code(exclusion: _Exclusion, code: TaskCode) -> list[str]:
    """Where the authors' scripts state a number of the exclusion rule, as "file:line" texts.

    Port of ``R/task-summaries.R::.task_rule_code()``. A bound counts in milliseconds and in seconds.
    """
    numbers = {"bound": [*exclusion.bounds, *(b / 1000 for b in exclusion.bounds)], "sd": []}
    if exclusion.sd is not None:
        numbers["sd"].append(exclusion.sd)
    where = zip(*(code.where[c].tolist() for c, _ in _WHERE), strict=True)
    return list(
        dict.fromkeys(
            f"{os.path.basename(file)}:{line}"
            for number, file, line, kind in where
            if any(math.isclose(number, n) for n in numbers[kind])
        )
    )


def _task_rule_stated(exclusion: _Exclusion, code: TaskCode) -> int:
    """How much of the exclusion rule the authors' scripts state: how many of its numbers, and 3 more
    when they state them all."""
    found = [
        *(
            any(math.isclose(n, b) or math.isclose(n, b / 1000) for n in code.bounds)
            for b in exclusion.bounds
        ),
        *([] if exclusion.sd is None else [exclusion.sd in code.sd]),
    ]
    return sum(found) + 3 * (bool(found) and all(found))


def _task_summaries(
    d: pd.DataFrame,
    cols: Mapping[str, str | None],
    format: str | None,
    tables: Mapping[str, pd.DataFrame],
    code: TaskCode | None = None,
    cache: dict[Any, Any] | None = None,
) -> list[dict[str, Any]]:
    """The summary columns of a task in the tables *tables* (by path), one record (dict) per column.

    Port of ``R/task-summaries.R::.task_summaries()``. *d* is the task's table with the standard columns,
    *cols* its roles, *format* the software that wrote it, *code* what the authors' scripts say
    (:func:`_task_code_bounds`); *cache* (a dict of the caller) keeps the participants of the tables'
    columns between calls for the tasks of one deposit. A record has the fields ``file``, ``column``,
    ``row_filter`` (the rows of a long table the column is about), ``participant_column``, ``measure``,
    ``statistic``, ``trials``, ``condition``, ``difference``, ``form``, ``exclusion``, ``code`` (where the
    scripts state the exclusion), ``agreement``, ``participants`` and ``correlation``; one without a value
    is left out.
    """
    code = code or TaskCode()
    cache = {} if cache is None else cache
    rows = _task_trial_rows(d)
    test = np.asarray(rows["trial"], dtype=bool) & ~np.asarray(rows["practice"], dtype=bool)
    if not test.any():
        return []
    who, ids = pd.factorize(d[".participant"].to_numpy()[test], use_na_sentinel=False)
    keys = {how: _task_id_key(ids, how) for how in ("plain", "digits", "number")}
    # the tables that name the task's participants, with their numeric columns; the values of the
    # participants are computed only when there is one
    found: list[tuple[str, dict[Any, pd.Series], _Participants, dict[Any, np.ndarray]]] = []
    for path, table in tables.items():
        columns = _columns(table)
        participants = _task_table_participants(path, columns, keys, cache)
        if participants is None:
            continue
        of_task = participants.at >= 0
        numbers = {
            name: x
            for name, column in columns.items()
            if name != participants.column
            and not _is_date(column)
            and (~np.isnan(x := _numbers(column)) & of_task).sum() >= _MIN_N
        }
        if numbers:
            found.append((path, columns, participants, numbers))
    if not found:
        return []

    condition = _task_condition_column(d, test, cols, format, code.words)
    conditions = [] if condition is None else [condition.column, *condition.others]
    bank = _task_summary_bank(d.loc[test], who, len(ids), cols, format, conditions, code)
    if not bank.rules:
        return []
    forms = _task_summary_forms(bank.rules)
    stated = {e: _task_rule_code(e, code) for e in {r.exclusion for r in bank.rules}}
    how_much = {e: _task_rule_stated(e, code) for e in stated}
    prefer = np.array([how_much[r.exclusion] for r in bank.rules])
    has = ~np.isnan(bank.values)
    filled = np.where(has, bank.values, 0.0)
    out: list[dict[str, Any]] = []
    for path, columns, participants, numbers in found:
        at = participants.at
        # the means over the table's rows, from the number of rows of each participant (the values of
        # 1,000 rules for each of 100,000 rows would take 800 MB)
        n_rows = np.bincount(at[at >= 0], minlength=len(ids))
        means = _divide(n_rows @ filled, n_rows @ has)
        # (two columns of a long table can name the same rows)
        tried: dict[bytes, dict[Any, _Match | None]] = {}
        for row_filter, group in _row_groups(columns, participants):
            of_group = group.tobytes()
            if of_group not in tried:
                tried[of_group] = {
                    name: _task_summary_best(x[group], at[group], means, bank, forms, prefer)
                    for name, x in numbers.items()
                }
            for name, match in tried[of_group].items():
                if match is None:
                    continue
                rule = match.rule
                record = {
                    "file": path,
                    "column": name,
                    "row_filter": row_filter,
                    "participant_column": participants.column,
                    "measure": rule.measure,
                    "statistic": rule.statistic,
                    "trials": rule.trials,
                    "condition": rule.condition,
                    "difference": rule.difference,
                    "form": match.form,
                    "exclusion": rule.exclusion.text,
                    "code": stated[rule.exclusion] or None,
                    "agreement": r_round(match.agreement, 3),
                    "participants": match.n,
                    "correlation": r_round(match.correlation, 3),
                }
                out.append({k: value for k, value in record.items() if value is not None})
    return out
