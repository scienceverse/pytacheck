"""What the trials of one task say about it (port of ``.task_stats()`` in ``R/task-stats.R``)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any, NamedTuple

import numpy as np
import pandas as pd

from metacheck._dtypes import STRING
from metacheck._r.base import r_round, r_sorted
from metacheck._values import as_float
from metacheck.datacheck._task_roles import (
    _TASK_CONDITION_NAME_RE,
    _TASK_CONDITION_VALUE_RE,
    _TASK_KIND_COLS,
    _TASK_MIN_TRIALS,
    _TASK_PART_COLS,
    _TASK_PRACTICE_RE,
    _TASK_STD_COLS,
    CodeWords,
    _matches,
    _task_as_correct,
    _task_as_text,
)
from metacheck.datacheck._task_tables import _TASK_NOT_TRIAL_RE
from metacheck.datacheck.behaverse import _bh_is_machinery_col

#: The longest median response time, in milliseconds, of a table that is described as a task: a
#: questionnaire shown by experiment software has a few rows per participant, each of which took
#: minutes.
_TASK_MAX_MEDIAN_RT = 30000

#: A column that cannot be the condition, by its name: what was answered, when, and by whom.
_TASK_CONDITION_NOT_RE = (
    r"^rt$|_rt$|^correct|^acc|resp|^key|answer|(?<!sen)time(?!dia)|(?<!candi)(?<!up)date|"
    r"onset|duration|latency|"
    r"^trial.?(num|index|n|nr|number|id)?$|^block.?(num|n|nr|index|id)?$|^order$|"
    r"session|^run|^age$|gender|^sex$|^id$|subject|participant|worker|prolific"
)
#: Values that are the names of jsPsych's kinds of screen, not conditions.
_TASK_PLUGIN_VALUE_RE = (
    r"-response|^survey|^html-|^instructions$|^preload$|^fullscreen$|^call-function$"
)
#: The fewest points (``_task_condition_points()``) of a column that is taken as the condition.
_TASK_CONDITION_MIN = 3.0


class TaskCondition(NamedTuple):
    """The condition column of a task, and up to three more of its factors, the best first."""

    column: str
    others: list[str]


def _drop_none(record: Mapping[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in record.items() if value is not None}


# -----------------------------------------------------------------------------
# The trials
# -----------------------------------------------------------------------------


def _rows_matching(x: pd.Series, pattern: str) -> np.ndarray:
    """Which rows of a column hold a text that matches a pattern, in lower case."""
    codes, values = pd.factorize(_task_as_text(x))
    return np.array([*_matches(pattern, [v.lower() for v in values]), False], dtype=bool)[codes]


def _task_trial_rows(d: pd.DataFrame) -> dict[str, np.ndarray]:
    """Port of ``.task_trial_rows()``: which rows of a task table are trials (``trial``), and which
    of those are practice (``practice``); two arrays of bool.

    A trial has an answer that was scored (when the file scores answers) or a response time (when
    it does not), and is no screen of instructions, fixation cross or questionnaire page; in Gorilla
    data it is a response event; and its kind of row repeats (at least three times per participant,
    the median).
    """
    low = [str(c).lower() for c in d.columns]

    def named(names: Sequence[str]) -> list[str]:
        return [c for c, n in zip(d.columns, low, strict=True) if n in names]

    def any_match(columns: Sequence[str], pattern: str) -> np.ndarray:
        out = np.zeros(len(d), dtype=bool)
        for column in columns:
            out |= _rows_matching(d[column], pattern)
        return out

    part_cols = [".kind", *named(_TASK_PART_COLS)]
    scored = d[".correct"].notna().to_numpy(dtype=bool)
    trial = scored if scored.any() else d[".rt"].notna().to_numpy(dtype=bool)
    trial = trial & ~any_match(part_cols, _TASK_NOT_TRIAL_RE)
    # Gorilla writes a row per event of a screen: a trial is a response event
    response_type = named(("response type", "response.type", "response_type"))
    zone_type = named(("zone type", "zone.type", "zone_type"))
    if response_type:
        event = _rows_matching(d[response_type[0]], "^response$")
    elif zone_type:
        event = _rows_matching(d[zone_type[0]], "^response")
    else:
        event = trial
    if (trial & event).any():
        trial = trial & event
    # a kind of row (in the software's own words: jsPsych's plugin and the researcher's name for
    # the part, Inquisit's trialcode, E-Prime's procedure) is a kind of trial only when it repeats:
    # a screen that comes once or twice per participant is no trial, even with a response time
    kind_cols = named((*_TASK_KIND_COLS, *_TASK_PART_COLS, ".loop"))
    if kind_cols and trial.any():
        rows = d.loc[trial]
        texts = [_task_as_text(rows[c]).fillna("NA") for c in kind_cols]
        kind = texts[0]
        for text in texts[1:]:
            kind = kind + "\x01" + text
        codes, kinds = pd.factorize(kind)
        if len(kinds) <= 30:
            each = pd.DataFrame({"kind": codes, "who": rows[".participant"].fillna("").to_numpy()})
            typical = each.groupby(["kind", "who"]).size().groupby("kind").median()
            practice_kind = _matches(_TASK_PRACTICE_RE, [k.lower() for k in kinds])
            repeats = (typical.to_numpy() >= 3) | np.array(practice_kind)
            if repeats.any():
                trial[trial] = repeats[codes]
    flagged = np.zeros(len(d), dtype=bool)
    for column in named(("practice", "is_practice", "ispractice")):
        flagged |= _task_as_correct(d[column]).fillna(False).to_numpy(dtype=bool)
    practice = trial & (flagged | any_match([*part_cols, ".block"], _TASK_PRACTICE_RE))
    # when every trial is practice by its name, that part is the task itself: the training phase of
    # a learning task, whose test is not scored
    if practice[trial].all():
        practice = np.zeros(len(d), dtype=bool)
    return {"trial": trial, "practice": practice}


# -----------------------------------------------------------------------------
# The condition
# -----------------------------------------------------------------------------


def _task_condition_points(
    cn: str,
    values: Sequence[str],
    min_share: float,
    missing: float,
    balanced: bool,
    code_words: CodeWords | None = None,
) -> float:
    """Port of ``.task_condition_points()``: the points of a column as the condition of a task.

    The weights are those of a logistic regression on the columns of 401 labelled tasks in 127
    studies (which columns the label names as a condition), rounded: a name that says condition
    (2), values that do (2), a name the authors' scripts divide the data by (1.25) or use at all
    (0.5), as many trials of each value for 80% of the participants (``balanced``, 0.75), 4 times
    the share of the rarest value (``min_share``: the values of a condition take even parts of the
    trials), filled in for 90% of the trials (1), at most 8 values (1); a name that says what was
    answered, when or by whom (-2), two values (-0.5), numbers as values (-0.25).
    """
    from metacheck.datacheck.task_summaries import _task_named_in_code

    low = cn.lower()
    words = code_words or CodeWords()
    numbers = [as_float(v) for v in values]
    return float(
        2 * _matches(_TASK_CONDITION_NAME_RE, [low])[0]
        + 2 * any(_matches(_TASK_CONDITION_VALUE_RE, [v.lower() for v in values]))
        + 1.25 * _task_named_in_code(cn, words.groupings)
        + 0.5 * _task_named_in_code(cn, words.words)
        + 0.75 * balanced
        + 4 * min_share
        + (missing <= 0.1)
        + (len(values) <= 8)
        - 2 * _matches(_TASK_CONDITION_NOT_RE, [low])[0]
        - 0.5 * (len(values) == 2)
        - 0.25 * all(n is not None and not math.isnan(n) for n in numbers)
    )


def _task_condition_column(
    d: pd.DataFrame,
    rows: np.ndarray,
    cols: Mapping[str, str | None],
    format: str | None = None,
    code_words: CodeWords | None = None,
) -> TaskCondition | None:
    """Port of ``.task_condition_column()``: the column that holds the condition of a trial
    (congruent or incongruent, go or no-go), found among the file's own columns in the rows
    ``rows``, the trials; None when there is none.

    A condition column has 2 to 12 values that each take at least 2% of the trials, is filled in for
    at least half of them, and changes within a participant. Each such column gets points
    (``_task_condition_points()``), and the one with the most is the condition when it has at least
    ``_TASK_CONDITION_MIN``. A task often has two or three factors: the next columns with enough
    points are its ``others`` (at most 3, the best first). ``cols`` are the source columns of the
    standard columns, which cannot be the condition, except the kind of row. ``code_words``: the
    names the authors' scripts use.
    """
    rows = np.asarray(rows, dtype=bool)
    taken = {*_TASK_STD_COLS, ".file", *(c for role, c in cols.items() if role != ".kind")}
    candidates = [c for c in d.columns if c not in taken]
    machinery = _bh_is_machinery_col(candidates, (format or "").lower())
    candidates = [c for c, m in zip(candidates, machinery, strict=True) if not m]
    if not candidates or not rows.any():
        return None
    trials = d.loc[rows]
    who, people = pd.factorize(trials[".participant"])
    points: dict[str, float] = {}
    for name in candidates:
        column = trials[name]
        # (a column with many values is no condition: seen in the first rows already)
        if column.iloc[:1000].nunique() > 16:
            continue
        codes, found = pd.factorize(_task_as_text(column))
        if not 2 <= len(found) <= 12:
            continue
        missing = float(np.mean(codes < 0))
        count = np.bincount(codes[codes >= 0])
        share = count / count.sum()
        if missing > 0.5 or share.min() < 0.02:
            continue
        values = r_sorted(found.tolist())
        if any(_matches(_TASK_PLUGIN_VALUE_RE, [v.lower() for v in values])):
            continue
        known = (codes >= 0) & (who >= 0)
        each = np.bincount(
            who[known] * len(found) + codes[known], minlength=len(people) * len(found)
        ).reshape(len(people), len(found))
        if np.mean(np.count_nonzero(each, axis=1) > 1) < 0.5:
            continue
        even = (each[:, 0] > 0) & (each == each[:, :1]).all(axis=1)
        points[name] = _task_condition_points(
            str(name), values, float(share.min()), missing, bool(np.mean(even) >= 0.8), code_words
        )
    # (the first of the columns with the highest score)
    ranked = sorted(
        (n for n, p in points.items() if p >= _TASK_CONDITION_MIN), key=lambda n: -points[n]
    )
    return TaskCondition(ranked[0], ranked[1:4]) if ranked else None


# -----------------------------------------------------------------------------
# The numbers
# -----------------------------------------------------------------------------

_EXACT = np.longdouble  # (R adds up in long double)


def _mean_of(x: np.ndarray, group: np.ndarray, n: int) -> np.ndarray:
    """The mean of ``x`` in each of the groups 0 to ``n - 1``, NaN for an empty group."""
    count = np.bincount(group, minlength=n)
    exact = x.astype(_EXACT)
    out = np.zeros(n, dtype=_EXACT)
    with np.errstate(invalid="ignore", divide="ignore"):
        np.add.at(out, group, exact)
        out /= count
        rest = np.zeros(n, dtype=_EXACT)
        np.add.at(rest, group, exact - out[group])
        out += rest / count
    return out.astype("float64")


def _mean(x: np.ndarray) -> float:
    return float(_mean_of(x, np.zeros(len(x), dtype=int), 1)[0])


def _round(x: float, digits: int) -> float:
    return float(r_round(x, digits))


def _task_split_half(a: Any, b: Any, min_n: int = 10) -> dict[str, Any] | None:
    """Port of ``.task_split_half()``: the correlation between the two halves of each participant's
    trials, corrected to the full number of trials with the Spearman-Brown formula (2r / (1 + r)).

    ``a`` and ``b`` are the participants' scores on the two halves. None for fewer than ``min_n``
    participants with both scores, when the scores do not vary, or when the corrected coefficient
    would be below -1 (a correlation of the halves below -1/3).
    """
    a, b = np.asarray(a, dtype="float64"), np.asarray(b, dtype="float64")
    both = np.isfinite(a) & np.isfinite(b)
    n = int(np.count_nonzero(both))
    if n < min_n:
        return None
    da = a[both].astype(_EXACT) - _mean(a[both])
    db = b[both].astype(_EXACT) - _mean(b[both])
    spread = np.sqrt((da * da).sum()) * np.sqrt((db * db).sum())
    if not spread > 0:
        return None
    r = float((da * db).sum() / spread)
    if r < -1 / 3:
        return None
    return {"coefficient": _round(2 * r / (1 + r), 3), "n": n}


def _task_mean_sd(x: Any, digits: int = 2) -> dict[str, Any] | None:
    """Port of ``.task_mean_sd()``: mean and standard deviation of the participants' scores
    (``mean``, ``sd``, ``n``), or None when no participant has a score."""
    x = np.asarray(x, dtype="float64")
    x = x[np.isfinite(x)]
    if not len(x):
        return None
    mean = _mean(x)
    out: dict[str, Any] = {"mean": _round(mean, digits)}
    if len(x) > 1:
        away = x.astype(_EXACT) - mean
        out["sd"] = _round(math.sqrt(float((away * away).sum() / (len(x) - 1))), digits)
    return {**out, "n": len(x)}


def _task_stats(
    d: pd.DataFrame,
    cols: Mapping[str, str | None],
    format: str | None = None,
    code_words: CodeWords | None = None,
) -> dict[str, Any] | None:
    """Port of ``.task_stats()``: what the trials of one task say about it; None when the table has
    no trials.

    Computed on the trials that are not practice (``_task_trial_rows()``).

    * Response times are given in milliseconds. A file whose median response time is below 20 is
      taken to record seconds (``recorded_unit``).
    * ``response_time`` is the mean and standard deviation, over participants, of each
      participant's mean response time on the trials answered correctly (on all trials when the file
      does not score answers).
    * ``accuracy`` is the mean and standard deviation, over participants, of each participant's
      proportion of correct answers. ``chance`` is one divided by the number of different responses
      given, and ``near_chance`` says that the mean is at most .05 above it.
    * ``reliability`` is the split-half reliability: each participant's trials are divided into the
      odd and the even ones (within each condition, in the order of the file), the participants'
      scores on the two halves are correlated, and the correlation is corrected with the
      Spearman-Brown formula. It is given for the response time, the accuracy and, for a condition
      column with two values, the difference in response time between the two conditions (the slower
      minus the faster).
    * ``quality``: the share of trials without a response time, and the share of response times below
      200 milliseconds.

    ``d`` is a task table (``_task_file_tables()``), ``cols`` the source columns of the standard
    columns, ``format`` the software that wrote the files, ``code_words`` the names the authors'
    scripts use. A field without a value is left out.
    """
    rows = _task_trial_rows(d)
    test = rows["trial"] & ~rows["practice"]
    if not test.any():
        return None
    t = d.loc[test]
    who, ids = pd.factorize(t[".participant"])
    n_trials = np.bincount(who[who >= 0], minlength=len(ids))
    rt = t[".rt"].to_numpy(dtype="float64", na_value=np.nan)
    answered = rt > 0
    # a table of trials has many trials per participant, each answered within seconds: a
    # questionnaire shown by experiment software has neither
    if not len(ids) or np.median(n_trials) < _TASK_MIN_TRIALS:
        return None
    typical_rt = float(np.median(rt[answered])) if answered.any() else None
    if typical_rt is not None and typical_rt > _TASK_MAX_MEDIAN_RT:
        return None
    condition = _task_condition_column(d, test, cols, format, code_words)

    # seconds or milliseconds
    unit = None if typical_rt is None else "s" if typical_rt < 20 else "ms"
    if unit == "s":
        rt = rt * 1000
    correct = t[".correct"].to_numpy(dtype="float64", na_value=np.nan)
    has_answer = ~np.isnan(correct)
    scored = bool(has_answer.any())
    # the trials a participant's mean response time is of
    timed = answered & (correct == 1) if scored else answered

    def per(x: np.ndarray, keep: np.ndarray) -> np.ndarray:
        """Each participant's mean of ``x`` over the rows ``keep``."""
        keep = keep & (who >= 0)
        return _mean_of(x[keep], who[keep], len(ids))

    if condition is None:
        cond = pd.Series(pd.NA, index=t.index, dtype=STRING)
    else:
        cond = _task_as_text(t[condition.column])
    level, names = pd.factorize(cond)
    # the odd and the even trials of each participant, within each condition
    order = pd.Series(level).groupby([who, level]).cumcount().to_numpy()
    odd = order % 2 == 0

    def split_half(x: np.ndarray, keep: np.ndarray) -> dict[str, Any] | None:
        return _task_split_half(per(x, keep & odd), per(x, keep & ~odd))

    # the levels of the condition, the one with the most trials first
    size = dict(
        zip(names.tolist(), np.bincount(level[level >= 0], minlength=len(names)), strict=True)
    )
    levels = sorted(r_sorted(list(size)), key=lambda name: -size[name])
    at = {name: level == names.get_loc(name) for name in levels}
    conditions = []
    for name in levels:
        trials_of = np.bincount(who[at[name] & (who >= 0)], minlength=len(ids))
        conditions.append(
            _drop_none(
                {
                    "name": name,
                    "trials_per_participant": float(np.median(trials_of[trials_of > 0])),
                    "response_time": _task_mean_sd(per(rt, timed & at[name])),
                    "accuracy": _task_mean_sd(per(correct, has_answer & at[name]), 4),
                }
            )
        )
    reliability = _drop_none(
        {
            "response_time": split_half(rt, timed),
            "accuracy": split_half(correct, has_answer) if scored else None,
            "condition_difference": _condition_difference(rt, timed, odd, at, per),
        }
    )

    responses = int(_task_as_text(t[".response"]).nunique())
    options = responses if 2 <= responses <= 10 else None
    accuracy = _task_mean_sd(per(correct, has_answer), 4) if scored else None
    if accuracy is not None and options is not None:
        accuracy["chance"] = _round(1 / options, 4)
        accuracy["near_chance"] = accuracy["mean"] <= accuracy["chance"] + 0.05
    blocks = None
    if t[".block"].notna().any():
        blocks = float(t[".block"].groupby(who).nunique().median())
    practice = None
    if rows["practice"].any():
        practice = float(
            pd.Series(rows["practice"]).groupby(d[".participant"].to_numpy()).sum().median()
        )
    return _drop_none(
        {
            "participants": len(ids),
            "participant_column": cols[".participant"],
            "trials": {
                "median": float(np.median(n_trials)),
                "min": int(n_trials.min()),
                "max": int(n_trials.max()),
            },
            "practice_trials": practice,
            "blocks": blocks,
            "stimuli": int(t[".stimulus"].nunique()) or None,
            "response_options": options,
            "response_time_column": None if unit is None else cols[".rt"],
            "accuracy_column": cols[".correct"] if scored else None,
            "condition_column": None if condition is None else condition.column,
            "other_condition_columns": (condition.others or None) if condition else None,
            "conditions": conditions or None,
            "response_time": None
            if unit is None
            else {
                **(_task_mean_sd(per(rt, timed)) or {}),
                "unit": "ms",
                "recorded_unit": unit,
                "trials": "answered correctly" if scored else "all",
            },
            "accuracy": accuracy,
            "reliability": {
                "method": "split-half (odd and even trials), Spearman-Brown corrected",
                **reliability,
            }
            if reliability
            else None,
            "quality": {}
            if unit is None
            else {
                "no_response": _round(_mean((~answered).astype("float64")), 4),
                "faster_than_200_ms": _round(_mean((rt[answered] < 200).astype("float64")), 4),
            },
        }
    )


def _condition_difference(
    rt: np.ndarray,
    timed: np.ndarray,
    odd: np.ndarray,
    at: Mapping[str, np.ndarray],
    per: Any,
) -> dict[str, Any] | None:
    """The difference in response time between the two conditions of a task (``at``: the rows of
    each), the slower minus the faster, and its split-half reliability; None for another number of
    conditions."""
    if len(at) != 2 or not all((timed & rows).any() for rows in at.values()):
        return None
    mean = {name: _mean(rt[timed & rows]) for name, rows in at.items()}
    slow, fast = max(at, key=lambda name: mean[name]), min(at, key=lambda name: mean[name])
    if slow == fast:
        return None

    def difference(keep: np.ndarray) -> np.ndarray:
        return np.asarray(per(rt, timed & keep & at[slow]) - per(rt, timed & keep & at[fast]))

    return _drop_none(
        {
            "contrast": f"{slow} minus {fast}",
            "response_time": _task_mean_sd(difference(np.ones(len(rt), dtype=bool))),
            **(_task_split_half(difference(odd), difference(~odd)) or {}),
        }
    )
