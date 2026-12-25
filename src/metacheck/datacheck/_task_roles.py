"""What the columns of a table of trials hold (port of the first half of ``R/task-stats.R``).

A table of trials has a row per trial of an experiment and columns such as "rt", "correct" and
"condition", whatever wrote it: the authors themselves, or experiment software (PsychoPy, jsPsych,
Inquisit, Gorilla, E-Prime, lab.js, OpenSesame, Behaverse). ``_task_roles()`` says which column
holds the participant, the response time, the accuracy and so on.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np
import pandas as pd
from pandas.api.types import is_bool_dtype, is_numeric_dtype

from metacheck._dtypes import BOOL, STRING
from metacheck._r.regex import grepl
from metacheck._values import as_float

#: The columns every task table gets, whatever wrote it.
_TASK_STD_COLS = (
    ".participant",
    ".block",
    ".trial",
    ".rt",
    ".correct",
    ".response",
    ".stimulus",
    ".kind",
)

#: The fewest trials a participant has (the median over participants) in a table that is described
#: as a task.
_TASK_MIN_TRIALS = 10

#: A column that names the participant, by its name.
_TASK_PARTICIPANT_RE = (
    r"subj|sbj|partic(?!le|ula)|^pp(n|t|id)?$|^vp(n|id)?$|(?<!ra)pid$|^s?id$|ssid|worker|prolific|"
    r"respondent|^user|run_id|observer|private.?id|public.?id|^agent_id$|^ppt|"
    r"^sub$|^sub[._ ]?(id|no|num|nr|number)$|^parti(?!tion|cle|cular|al|san)|^id[._ ]?(no|num|number|nr)$|"
    r"^pp[._ ]?(nr|no|num|number)$|^part[._ ]?(numb?|no|nr|id)$|^pt[._ ]?(num|id)$|"
    r"^(child|infant|personal|rater|player|patient|student|listener|reader|learner)[._ ]?id$|"
    r"^unique[._ ]?id$|^uin$|^sujet|^session[._ ]?id$|^recording_session_label$|^person$|"
    r"^study[._ ]?id$"
)
#: A column with a participant's name that is something said of the participant ("subjResponse",
#: "subject_age", "participant_status"). (Not "respondent" and "agent_id", which name one, and
#: also not a subjective value; R: U294.)
_TASK_PARTICIPANT_NOT_RE = (
    r"resp(?!ondent)|subjective|rating|age(?!nt_id)|gender|sex|status|group|cond|device|browser|"
    r"os$|date|time|session(?![._ ]?(id|label))|(^|[._ ])rt$|trial|index|order|viewport|size|count"
)
#: Names of a participant that are second choices: a session's, a study's or a run's number,
#: Gorilla's public ID, and the numbers recruitment sites give.
_TASK_PARTICIPANT_WEAK_RE = r"session|study|^run|public|prolific|worker|mturk|sona"
#: Names that can be a participant's and can be something else (a serial number, the name of a
#: picture): see ``_task_participant_unclear()``.
_TASK_PARTICIPANT_UNCLEAR_RE = r"^[ps][._ ]?(no|nr|num|number)$|^name$|^num$"
#: The experiment a column belongs to, at the start of its name, in a table with the experiments
#: beside each other ("Experiment 1: ID").
_TASK_EXPERIMENT_PREFIX_RE = r"^(exp|expt|experiment|study)[._ ]?[0-9]+[a-z]? *[:._-] *"
#: Names of a response time.
_TASK_RT_RES = (
    r"(^|[^a-z])(rt|reaction[._ -]?time|response[._ -]?time|latency|resp[._ -]?time)([^a-z]|$)",
    # "RT" in capitals within a name ("TagRT", "RTRecog", "quest.RT")
    r"(^|[a-z0-9_.])RTs?($|[A-Z0-9_.])",
)
#: A response-time column that is not the time of one answer: a transformed or averaged one, or the
#: time of a second answer (a confidence rating). (The short words only at the end of a word, or
#: right before the name of the time: "priming_rt" is no minimum and "phonological_rt" no logarithm;
#: R: U295.)
_TASK_RT_NOT_RE = (
    r"(log(ged|n|trans(formed)?)?|sum(med)?|max(imum)?|min(imum|us|utes?)?)(?![a-z])|"
    r"(?<![a-z])(log(ged|n|trans(formed)?)?|sum(med)?|max(imum)?|min(imum)?)"
    r"(?=z?(rt|reaction|resp|latency|reading|decision|answer))|"
    r"^z|_z$|mean|avg|average|median|(^|[._])sd([._]|$)|total|conf(?!l)|rating|cumul|"
    r"elapsed|^d_|deadline|limit|criterion|cutoff|threshold|trim|outlier|eligible|within|"
    # (E-Prime's "<object>.RTTime" is the clock time of the answer, not its duration, which is
    # "<object>.RT")
    r"[.]rttime$"
)
#: Words of a column name that say it holds right and wrong answers; words that, right after such
#: a word, make it the right answer itself ("correct response", "corr_ans"); and words that make it
#: a count or share of right answers, or something else.
_TASK_ACC_WORDS = frozenset(
    [
        "acc",
        "accuracy",
        "correct",
        "corr",
        "correctness",
        "crct",
        "iscorrect",
        "corrects",
        "hit",
        "error",
        "errors",
        "incorrect",
    ]
)
_TASK_ANSWER_WORDS = frozenset(
    [
        "resp",
        "response",
        "responses",
        "key",
        "keys",
        "ans",
        "answer",
        "button",
        "side",
        "choice",
        "option",
        "word",
        "image",
        "stim",
        "stimulus",
        "location",
        "position",
        "path",
        "action",
        "state",
        "item",
        "value",
        "letter",
    ]
)
_TASK_ACC_NOT_WORDS = frozenset(
    [
        "rate",
        "prop",
        "proportion",
        "pct",
        "percent",
        "perc",
        "mean",
        "avg",
        "average",
        "total",
        "sum",
        "count",
        "n",
        "num",
        "number",
        "feedback",
        "eligible",
        "sd",
        "trials",
    ]
)
#: Words that say that 1 is a wrong answer.
_TASK_ERROR_WORDS = frozenset(("error", "errors", "incorrect", "iserror", "isincorrect"))

_TASK_TRIAL_RE = (
    r"^(trial|trials)([._ ]?(n|nr|num|number|no|index|idx|id|count|counter|in[._ ]?block))?$|"
    r"^trialnum|thisn$|^event[._ ]index$|^count_trial"
)
_TASK_BLOCK_RE = (
    r"^block([._ ]?(n|nr|num|number|no|index|id|code|name|type))?$|^blockcode$|^blocknum$"
)
_TASK_RESPONSE_RE = (
    r"^(response|responses|resp|key_?press|choice|answer|key|button_pressed)$|[.](keys|resp)$"
)
_TASK_STIMULUS_RE = (
    r"^(stimulus|stim|item|word|image|picture|target|stimulusitem1|stimulus_description)$"
)
#: Columns that say what kind of row a row is (a trial, a screen of instructions), in the
#: software's own words.
_TASK_KIND_COLS = (
    "trial_type",
    "trialcode",
    "procedure",
    "procedure[trial]",
    "display",
    "screen name",
    "screen.name",
    "zone type",
    "zone.type",
    "sender",
    "running",
    "block_type",
    "stimulus_type",
)
#: Columns that name the task a row belongs to: a table can hold several.
_TASK_TASK_COLS = (
    "task",
    "task_name",
    "task name",
    "task.name",
    "taskname",
    "experiment",
    "expname",
    "experimentname",
    "instrument_id",
    "exp",
)
#: Columns that name the part of the study a row belongs to, which is a task of its own when the
#: table has several.
_TASK_STAGE_COLS = (
    "phase",
    "stage",
    "task_type",
    "tasktype",
    "task type",
    "task.type",
    "exp_part",
    "exp.part",
    "experiment_part",
    "trialphase",
    "trial_phase",
    "experiment_phase",
    "study_phase",
    "section",
)
#: Columns that name the part of a trial a row is (jsPsych's own tutorial marks its rows with
#: ``task``: "fixation" or "response").
_TASK_PART_COLS = (
    "task",
    "test_part",
    "phase",
    "part",
    "trial_part",
    "screen",
    "trial_name",
    "trialcode",
)
#: A practice trial, by the name of its block or kind. ("familiarisation", not "familiar":
#: "SocialFamiliar" and "Unfamiliar" are conditions. Nor "constraint", "democrat", "demographic"
#: and "practical"; R: U296.)
_TASK_PRACTICE_RE = (
    r"prac(?!tical)|(?<!s)train(?!t)|demo(?!cra|gra|ti)|example|warm.?up|familiari[sz]"
)
#: A condition column, by its name and by its values.
_TASK_CONDITION_NAME_RE = (
    r"cond|congru|compat|valid|trial.?type|^type$|cue|go.?no|switch|load|soa|prime|"
    r"target|distract|flank|stim.?type|categor|manip|level|difficult|set.?size|"
    r"^trialcode$|^procedure$"
)
_TASK_CONDITION_VALUE_RE = (
    r"^(in)?congruent$|^(in)?compatible$|^(no.?)?go$|^(in)?valid$|^neutral$|^switch$|"
    r"^repeat$|^stay$|^lure$|^standard$|^deviant$|^old$|^new$|^easy$|^hard$|^same$|"
    r"^different$|^con$|^inc$|^incon$"
)
#: A column that numbers the occasions of one participant (a session, a run, a day), by its name:
#: its values fill stretches of rows as a participant's do, but name no participant.
_TASK_OCCASION_RE = (
    r"^(session|sess|run|day|visit|wave|time[._ ]?point|occasion)s?[._ ]?(nr|no|num|number|index)?$"
)
#: The two columns that number the cells of the matrices of a MATLAB file: they fill stretches of
#: rows too.
_TASK_MAT_INDEX_COLS = ("mat_row", "mat_column")

_TRUE_WORDS = frozenset(("1", "1.0", "true", "correct", "yes", "hit", "right"))
_FALSE_WORDS = frozenset(("0", "0.0", "false", "incorrect", "no", "wrong", "miss", "error"))
#: Of these, the ones that say "right" or "wrong" whatever the name of the column.
_ANSWER_WORDS = frozenset(("correct", "incorrect", "hit", "miss", "right", "wrong", "error"))
#: Numbers that stand for "no answer" in a column of right and wrong answers.
_TASK_NO_ANSWER_CODES = frozenset(
    ("-1", "-1.0", "9", "99", "999", "9999", "-9", "-99", "-999", "-9999")
)
_NO_ANSWER_WORDS = frozenset(("", "na", "null", "nan", "none"))
_NO_TEXT = frozenset(("", "NA", "NULL", "NONE", "[]"))
_BLANKS = " \t\r\n"


class TaskRoles(dict[str, "str | None"]):
    """The source column of each standard column (``None`` where there is none).

    ``error``: the accuracy column counts errors. ``per_participant``: the table has a row
    per participant. ``correct_one_value``: a column of answers that are all right or all wrong.
    """

    error: bool = False
    per_participant: bool = False
    correct_one_value: str | None = None

    @property
    def measured(self) -> bool:
        """Whether there are response times or right and wrong answers."""
        return self[".rt"] is not None or self[".correct"] is not None

    def replace(self, **columns: str | None) -> TaskRoles:
        """A copy with other columns for some of the roles (``participant=None``)."""
        out = TaskRoles(self)
        out.error = self.error
        out.per_participant = self.per_participant
        out.correct_one_value = self.correct_one_value
        out.update({f".{role}": column for role, column in columns.items()})
        return out


@dataclass(frozen=True)
class CodeWords:
    """The names the authors' scripts use (``words``) and those they divide the data by.

    What ``.task_code_words()`` returns: a character vector with the attribute ``groupings``.
    """

    words: frozenset[str] = frozenset()
    groupings: frozenset[str] = frozenset()


# -----------------------------------------------------------------------------
# The values of a column
# -----------------------------------------------------------------------------


def _series(x: Any) -> pd.Series:
    return x if isinstance(x, pd.Series) else pd.Series(x)


def _by_value(x: pd.Series, convert: Callable[[Any], Any]) -> tuple[np.ndarray, list[Any]]:
    """For each row the position of its value in the list of converted values, whose last item is
    ``None`` (a missing value): a column has far fewer different values than rows."""
    codes, values = pd.factorize(x)
    return codes, [*(convert(v) for v in values), None]


def _text(value: Any) -> str | None:
    """One value as text, without the blanks around it."""
    from metacheck.datacheck.files import _r_as_character

    text = value if isinstance(value, str) else _r_as_character(value)
    return None if text is None else text.strip(_BLANKS)


def _task_as_text(x: Any) -> pd.Series:
    """Port of ``.task_as_text()``: trimmed text (dtype ``string``), missing for an empty value,
    "NA", "NULL", "NONE" and "[]"."""

    def convert(value: Any) -> str | None:
        text = _text(value)
        return None if text is None or text.upper() in _NO_TEXT else text

    x = _series(x)
    codes, texts = _by_value(x, convert)
    return pd.Series(np.array(texts, dtype=object)[codes], index=x.index, dtype=STRING)


def _filled(x: pd.Series) -> np.ndarray:
    """Which values of a column are not missing, as ``_task_as_text()`` has it."""
    if is_numeric_dtype(x.dtype):
        return x.notna().to_numpy(dtype=bool)
    return _task_as_text(x).notna().to_numpy(dtype=bool)


def _codes(x: Any) -> np.ndarray:
    """The different texts of a column as numbers from 0, in the order in which they come first;
    -1 for a missing value."""
    return np.asarray(pd.factorize(_task_as_text(x))[0])


_THOUSANDS = re.compile(r"[1-9][0-9]{0,2}(,[0-9]{3})+([.][0-9]+)?")


def _task_as_number(x: Any) -> pd.Series:
    """Port of ``.task_as_number()``: numbers (``float64``); of a list of numbers as PsychoPy
    writes the times of several key presses ("[0.53, 0.91]"), the first. An infinite number is
    missing: one such time left a participant without a mean (R: U309). In a column of numbers
    below 1000, "1,234" is 1234 (R: U375)."""
    x = _series(x)
    if is_numeric_dtype(x.dtype) and not is_bool_dtype(x.dtype):
        number = x.to_numpy(dtype="float64", na_value=np.nan)
    else:
        codes, texts = _by_value(x, _text)
        numbers = [
            as_float(re.split(r"[\],]", t[1:], maxsplit=1)[0] if t[:1] == "[" else t) if t else None
            for t in texts
        ]
        # (a comma of the thousands, not of the decimals: "0,912" beside "1,234")
        comma = [t is not None and "," in t and t[0] != "[" for t in texts]
        others = [n for n, c in zip(numbers, comma, strict=True) if n is not None and not c]
        if (
            any(comma)
            and any(n >= 100 for n in others)
            and all(n < 1000 for n in others)
            and all(_THOUSANDS.fullmatch(t) for t, c in zip(texts, comma, strict=True) if c and t)
        ):
            numbers = [
                as_float(t.replace(",", "")) if c and t else n
                for t, c, n in zip(texts, comma, numbers, strict=True)
            ]
        number = np.array(numbers, dtype="float64")[codes]
    return pd.Series(np.where(np.isfinite(number), number, np.nan), index=x.index)


def _task_as_correct(x: Any) -> pd.Series:
    """Port of ``.task_as_correct()``: True and False for a column of right and wrong answers
    (1/0, true/false, correct/incorrect), missing for no answer (dtype ``boolean``); missing for
    every value when the column is not one."""
    x = _series(x)
    if is_bool_dtype(x.dtype):
        known: pd.Series = x.astype(BOOL)
        return known
    codes, words = _by_value(x, lambda v: (_text(v) or "").lower())
    answers = [True if w in _TRUE_WORDS else False if w in _FALSE_WORDS else None for w in words]
    other = {
        w
        for w, a in zip(words, answers, strict=True)
        if a is None and w is not None and w not in _NO_ANSWER_WORDS
    }
    # (one number that stands for no answer, beside both 1 and 0: -1, 99, 999)
    no_answer = len(other) == 1 and other <= _TASK_NO_ANSWER_CODES and {True, False} <= set(answers)
    if other and not no_answer:
        answers = [None] * len(answers)
    return pd.Series(np.array(answers, dtype=object)[codes], index=x.index, dtype=BOOL)


# -----------------------------------------------------------------------------
# The names of the columns
# -----------------------------------------------------------------------------


def _column_names(df: pd.DataFrame) -> list[str]:
    return [str(c) for c in df.columns]


def _lower(nm: Sequence[Any]) -> list[str]:
    return [str(n).strip(_BLANKS).lower() for n in nm]


def _matches(pattern: str, names: Sequence[str]) -> list[bool]:
    """Which names match a pattern of metacheck."""
    return list(grepl(pattern, list(names), perl=True))


_CAPITAL_AFTER_SMALL = re.compile(r"([a-z0-9])([A-Z])")
_RT_BEFORE_SMALL = re.compile(r"(^|[^A-Za-z])(RT)(?=[a-z])")
_NOT_WORD = re.compile(r"[^a-z0-9]+")
_NUMBER_AT_END = re.compile(r"(?<=[a-z])[0-9]+$")


def _task_name_words(nm: Sequence[Any]) -> list[list[str]]:
    """Port of ``.task_name_words()``: the words of each column name, in lower case: split at
    anything that is not a letter or digit, and where a capital follows a small letter
    ("choiceCorrect", "RTraw")."""
    out = []
    for name in nm:
        apart = _RT_BEFORE_SMALL.sub(r"\1\2 ", _CAPITAL_AFTER_SMALL.sub(r"\1 \2", str(name)))
        out.append([w for w in _NOT_WORD.split(apart.lower()) if w])
    return out


def _task_rt_name(nm: Sequence[Any]) -> list[bool]:
    """Port of ``.task_rt_name()``: whether each column name is that of a response time."""
    names = [str(n) for n in nm]
    low = _lower(names)
    by_words = [
        any(
            w in ("reactiontime", "responsetime", "rt", "rts")
            or (
                after == "time"
                and w in ("reaction", "response", "resp", "answer", "reading", "decision")
            )
            for w, after in zip(words, [*words[1:], ""], strict=False)
        )
        for words in _task_name_words(names)
    ]
    return [
        (words or usual or capitals) and not other
        for words, usual, capitals, other in zip(
            by_words,
            _matches(_TASK_RT_RES[0], low),
            _matches(_TASK_RT_RES[1], names),
            _matches(_TASK_RT_NOT_RE, low),
            strict=True,
        )
    ]


def _task_acc_name(nm: Sequence[Any]) -> list[bool]:
    """Port of ``.task_acc_name()``: whether each column name is that of right and wrong answers:
    it has a word that says so, not followed by a word that makes it the right answer itself, and
    no word that makes it a count or a share."""
    out = []
    for words in _task_name_words(nm):
        words = [_NUMBER_AT_END.sub("", w) for w in words]
        out.append(
            _TASK_ACC_NOT_WORDS.isdisjoint(words)
            and any(
                w in _TASK_ACC_WORDS and after not in _TASK_ANSWER_WORDS
                for w, after in zip(words, [*words[1:], ""], strict=False)
            )
        )
    return out


def _counts_errors(column: str, values: pd.Series) -> bool:
    """Whether 1 in an accuracy column is a wrong answer: by the words of its name ("isError" as
    well as "error"), and not when its values themselves say "correct" (R: U297)."""
    words = {_NUMBER_AT_END.sub("", w) for w in _task_name_words([column])[0]}
    if words.isdisjoint(_TASK_ERROR_WORDS):
        return False
    said = {str(v).strip(_BLANKS).lower() for v in values.dropna().unique()}
    return said.isdisjoint(_ANSWER_WORDS)


def _task_software(df: pd.DataFrame) -> str | None:
    """Port of ``.task_software()``: the software that wrote a table of trials, by its column
    names; None for a table the authors made themselves."""
    from metacheck.datacheck._checks_format import (
        data_check_is_behaverse,
        data_check_is_inquisit,
        data_check_is_jspsych,
        data_check_is_psychopy,
    )

    names = _column_names(df)
    low = {n.lower() for n in names}
    if data_check_is_jspsych(df):
        return "jsPsych"
    if data_check_is_inquisit(df):
        return "Inquisit"
    if data_check_is_psychopy(df):
        return "PsychoPy"
    if data_check_is_behaverse(df) and "instrument_id" in names:
        return "Behaverse"
    if low & {"zone type", "zone.type", "tree node key", "tree.node.key"}:
        return "Gorilla"
    if {"sender", "ended_on", "duration"} <= low:
        return "lab.js"
    if "subject_nr" in low and any(n.startswith("count_") for n in low):
        return "OpenSesame"
    if any(n.endswith(".RT") for n in names) and any(
        n.endswith((".ACC", ".RESP", ".OnsetTime")) for n in names
    ):
        return "E-Prime"
    return None


# -----------------------------------------------------------------------------
# The participants
# -----------------------------------------------------------------------------


def _task_participant_runs(df: pd.DataFrame, not_: Collection[str | None] = ()) -> int | None:
    """Port of ``.task_participant_runs()``: the position of the column that names the participants
    by how the rows are ordered.

    Each of its values fills one unbroken stretch of rows, of at least ``_TASK_MIN_TRIALS`` rows
    (median), and it has at least 3 values. A column named as a block, trial, condition, stimulus,
    response, part of the study or occasion is none; nor one of at most 12 words without digits
    (blocked conditions: "happy", "sad", "neutral"). Of several, the one with the most values.
    ``not_``: the names of columns already given another role.
    """
    if len(df) < 3 * _TASK_MIN_TRIALS:
        return None
    names = _column_names(df)
    low = _lower(names)
    other = {
        *_TASK_KIND_COLS,
        *_TASK_TASK_COLS,
        *_TASK_STAGE_COLS,
        *_TASK_PART_COLS,
        *_TASK_MAT_INDEX_COLS,
    }
    named = _matches(
        "|".join(
            f"(?:{p})"
            for p in (
                _TASK_BLOCK_RE,
                _TASK_TRIAL_RE,
                _TASK_CONDITION_NAME_RE,
                _TASK_STIMULUS_RE,
                _TASK_RESPONSE_RE,
                _TASK_OCCASION_RE,
            )
        ),
        low,
    )
    rt, acc = _task_rt_name(names), _task_acc_name(names)
    best, most = None, 0
    for j, name in enumerate(names):
        if named[j] or rt[j] or acc[j] or name in not_ or low[j] in other:
            continue
        column = df.iloc[:, j]
        if is_numeric_dtype(column.dtype) and not is_bool_dtype(column.dtype):
            numbers = column.dropna().to_numpy(dtype="float64")
            if (numbers != np.round(numbers)).any():
                continue
        codes = _codes(column)
        n = int(codes.max()) + 1
        # (numbered in the order in which they come first: each value fills one stretch of rows
        # when the numbers never go down)
        if n <= most or n < 3 or codes.min() < 0 or (np.diff(codes) < 0).any():
            continue
        if np.median(np.bincount(codes)) < _TASK_MIN_TRIALS:
            continue
        values = _task_as_text(column).unique().tolist()
        if n <= 12 and not any(re.search("[0-9]", v) for v in values):
            continue
        if any(_matches(_TASK_CONDITION_VALUE_RE, values)):
            continue
        best, most = j, n
    return best


def _task_participant_unclear(df: pd.DataFrame) -> int | None:
    """Port of ``.task_participant_unclear()``: the position of the column that names the
    participants by a name that can also be something else.

    It has at least 2 values, with at least ``_TASK_MIN_TRIALS`` rows each (the median). The values
    of a column called only "name" or "num" must also each fill one or two stretches of rows (on
    average), as when the files of participants are joined: the names of pictures change from trial
    to trial.
    """
    names = _column_names(df)
    low = _lower(names)
    candidates = [j for j, m in enumerate(_matches(_TASK_PARTICIPANT_UNCLEAR_RE, low)) if m]
    for j in sorted(candidates, key=lambda j: low[j] in ("name", "num")):
        text = _task_as_text(df.iloc[:, j])
        codes = _codes(text[text.notna() & (text != names[j])])
        n = int(codes.max(initial=-1)) + 1
        if n < 2 or np.median(np.bincount(codes)) < _TASK_MIN_TRIALS:
            continue
        if low[j] in ("name", "num") and np.count_nonzero(np.diff(codes)) + 1 > 2 * n:
            continue
        return j
    return None


_QUALTRICS = frozenset(
    [
        "startdate",
        "enddate",
        "recordeddate",
        "responseid",
        "durationinseconds",
        "distributionchannel",
        "userlanguage",
        "progress",
    ]
)
_ID_NOT_WORDS = frozenset(
    ["trial", "stim", "stimulus", "item", "event", "node", "image", "row", "index"]
)


def _task_is_survey(df: pd.DataFrame) -> bool:
    """Port of ``.task_is_survey()``: whether a table in which no participant and no response time
    was found has a row per person or per item.

    It has columns that Qualtrics writes, or an identifier that differs in nearly every row (a
    column called an ID, not that of a trial or an item shown; or a first column without a name
    that holds text). Its "correct" column is then the answer to a question of a survey, or
    something said of the item.
    """
    names = _column_names(df)
    if len(_QUALTRICS & {re.sub("[^a-z]+", "", n.lower()) for n in names}) >= 3:
        return True

    def differs(column: pd.Series) -> bool:
        text = _task_as_text(column).dropna()
        return len(text) >= 0.95 * len(df) and text.nunique() >= 0.95 * len(df)

    for j, words in enumerate(_task_name_words(names)):
        if (
            {"id", "ids"} & set(words)
            and _ID_NOT_WORDS.isdisjoint(words)
            and differs(df.iloc[:, j])
        ):
            return True
    first = df.iloc[:, 0]
    return (
        names[0] in ("", "V1", "X", "...1", "Unnamed: 0")
        and (is_bool_dtype(first.dtype) or not is_numeric_dtype(first.dtype))
        and bool(_task_as_number(first).isna().all())
        and differs(first)
    )


# -----------------------------------------------------------------------------
# The roles of the columns
# -----------------------------------------------------------------------------


def _task_rt_values_ok(x: Any) -> bool:
    """Port of ``.task_rt_values_ok()``: whether the values of a column can be response times.

    At least 10 values that are numbers, 10 of them different, of which at least 90% are 0 or more.
    A trial without a response is often left empty, "null" or -1, so missing values, and a single
    negative number that many rows repeat (a code for no response), do not count against a column.
    """
    v = _task_as_number(x).to_numpy()
    v = v[np.isfinite(v)]
    if len(np.unique(v[v < 0])) == 1:
        v = v[v >= 0]
    return len(v) >= 10 and len(np.unique(v)) >= 10 and float(np.mean(v >= 0)) >= 0.9


_DECIMALS = r"^-?[0-9]*[.][0-9]{3,}(e-?[0-9]+)?$"
_RT_END = re.compile(r"[._]rt$")
_RT_OR_ACC_END = re.compile(r"[._ ]?(rt|acc|corr|correct|accuracy)$")
_RT_OR_KEYS_END = re.compile(r"[._ ]?(rt|keys|resp)$")


def _task_roles(df: pd.DataFrame, software: str | None = None) -> TaskRoles:
    """Port of ``.task_roles()``: which column of a table of trials holds what.

    The response time is a column with such a name (``_task_rt_name()``) and such values
    (``_task_rt_values_ok()``); the accuracy a column of right and wrong answers by its name
    (``_task_acc_name()``) and values; of several, the first that is filled in at least half as
    many rows as the fullest, and for the accuracy the one that goes with the response time
    ("key_resp.corr" with "key_resp.rt"). The participant is the column with a participant's name
    and the most different values.
    """
    names = _column_names(df)
    low = _lower(names)
    roles = TaskRoles(dict.fromkeys(_TASK_STD_COLS))
    masks: dict[int, np.ndarray] = {}

    def mask(j: int) -> np.ndarray:
        if j not in masks:
            masks[j] = _filled(df.iloc[:, j])
        return masks[j]

    def filled(j: int) -> int:
        return int(np.count_nonzero(mask(j)))

    def steady(js: list[int]) -> int | None:
        # (the first that is filled in at least half as many rows as the fullest: versions of one
        # experiment that ask two questions in turn choose the same column)
        if len(js) < 2:
            return js[0] if js else None
        n = [filled(j) for j in js]
        return next(j for j, k in zip(js, n, strict=True) if k >= max(n) / 2)

    def not_practice(js: list[int]) -> list[int]:
        # (the column of a practice screen only when there is no other: E-Prime and PsychoPy
        # record practice with objects of its own)
        practice = _matches(_TASK_PRACTICE_RE, [low[j] for j in js])
        return [j for j, p in zip(js, practice, strict=True) if not p] or js

    def first(pattern: str, taken: Collection[int | None] = ()) -> str | None:
        for j, found in enumerate(_matches(pattern, low)):
            if found and j not in taken and filled(j) > 0:
                return names[j]
        return None

    def times(columns: Sequence[str]) -> list[int]:
        return [
            j
            for j, m in enumerate(_task_rt_name(columns))
            if m and _task_rt_values_ok(df.iloc[:, j])
        ]

    # the response time
    rts = times(names)
    # the response time of a rating (or a confidence judgement) only when there is no other: then
    # the rating is the task
    if not rts:
        rts = times([_without_rating(n) for n in names])
    # lab.js names the time a screen was shown "duration"
    if not rts and software == "lab.js":
        rts = [j for j, n in enumerate(low) if n == "duration"]

    # (a screen left with one key, "space" to go on, is no answer: its response time only when
    # there is no other)
    def one_key(j: int) -> bool:
        stem = _RT_END.sub("", low[j])
        for end in (".keys", ".resp", ".response", "_keys"):
            if stem + end in low:
                keys = df.iloc[:, low.index(stem + end)]
                return int(_task_as_text(keys).nunique()) == 1
        return False

    rt = steady(not_practice([j for j in rts if not one_key(j)] or rts))
    if rt is not None:
        roles[".rt"] = names[rt]

    # the accuracy (OpenSesame names that of a response item "correct_<item>")
    named = zip(_task_acc_name(names), _matches("^correct_[a-z0-9_]*response$", low), strict=True)
    scores: dict[int, int] = {}  # the number of different answers of each column that scores them
    for j, name in enumerate(named):
        if any(name):
            answers = _task_as_correct(df.iloc[:, j]).dropna()
            if len(answers) >= 10:
                scores[j] = int(answers.nunique())
    accs = [j for j, n in scores.items() if n == 2]
    if not accs:
        # (a column of answers that are all right, or all wrong, is taken as the accuracy column
        # only when other files of the task score both in it: _task_adopt_correct())
        one_value = steady(not_practice([j for j, n in scores.items() if n == 1]))
        roles.correct_one_value = None if one_value is None else names[one_value]
    if len(accs) > 1 and rt is not None:
        stem = _RT_OR_ACC_END.sub("", low[rt])
        accs = [j for j in accs if _RT_OR_ACC_END.sub("", low[j]) == stem] or accs
    acc = steady(not_practice(accs))
    if acc is not None:
        roles[".correct"] = names[acc]
        roles.error = _counts_errors(names[acc], df.iloc[:, acc])

    # the participant
    who, roles.per_participant = _named_participants(df, rt, mask)
    if who is None:
        who = _task_participant_unclear(df)
    if who is None:
        # without a participant's name: a column whose values each fill one stretch of rows, as
        # when the files of single participants are joined
        who = _task_participant_runs(df, (roles[".rt"], roles[".correct"]))
    if who is not None:
        roles[".participant"] = names[who]

    # the rest
    roles[".trial"] = first(_TASK_TRIAL_RE)
    roles[".block"] = first(_TASK_BLOCK_RE)
    responses = [
        j for j, m in enumerate(_matches(_TASK_RESPONSE_RE, low)) if m and j not in (rt, acc)
    ]
    if len(responses) > 1 and rt is not None:
        stem = _RT_OR_KEYS_END.sub("", low[rt])
        responses = [j for j in responses if _RT_OR_KEYS_END.sub("", low[j]) == stem] or responses
    response = max(responses, key=filled, default=None)
    if response is not None:
        roles[".response"] = names[response]
    roles[".stimulus"] = first(_TASK_STIMULUS_RE, (rt, acc, response))
    roles[".kind"] = next(
        (names[j] for j, n in enumerate(low) if n in _TASK_KIND_COLS and filled(j) > 0), None
    )
    return roles


def _without_rating(name: str) -> str:
    return re.sub("rating|confidence|conf", "", name, flags=re.IGNORECASE)


def _named_participants(
    df: pd.DataFrame, rt: int | None, mask: Callable[[int], np.ndarray]
) -> tuple[int | None, bool]:
    """The position of the column that names the participants by its name, and whether every such
    column differs in every row (the table then has a row per participant). ``rt``: the position
    of the response time; ``mask``: which rows of a column are filled in."""
    low = _lower(_column_names(df))
    n_rows = len(df)
    prefix = [m[0] if (m := re.match(_TASK_EXPERIMENT_PREFIX_RE, n)) else "" for n in low]
    own_name = [n[len(p) :] for n, p in zip(low, prefix, strict=True)]
    by_name = zip(
        _matches(_TASK_PARTICIPANT_RE, low),
        _matches(_TASK_PARTICIPANT_RE, own_name),
        _matches(_TASK_PARTICIPANT_NOT_RE, low),
        strict=True,
    )
    who = [j for j, (a, b, other) in enumerate(by_name) if (a or b) and not other and mask(j).any()]
    texts = {j: _task_as_text(df.iloc[:, j]) for j in who}
    # (numbers with three or more decimals are a participant's mean or standard deviation, or a
    # clock time: "subjM", "subj_q_txt.started")
    who = [j for j in who if np.mean(_matches(_DECIMALS, texts[j].dropna().tolist())) <= 0.5]
    # (experiments beside each other in one table: the participant of the experiment of the
    # response time)
    if rt is not None:
        who = [j for j in who if prefix[j] == prefix[rt]] or who
    if not who:
        return None, False
    k = {j: int(texts[j].nunique()) for j in who}
    # (a column that differs in every row names no participant of a table of trials: such a table
    # has a row per participant)
    per_participant = n_rows > 1 and all(k[j] == n_rows for j in who)
    who = [j for j in who if k[j] < n_rows or n_rows == 1]
    # (a column that is empty in most of the trials, the rows with a response time, names no
    # participant of those trials when another is filled in them: a recruitment code written once
    # per participant beside "participant")
    if len(who) > 1:
        trials = np.ones(n_rows, dtype=bool) if rt is None else mask(rt)
        n = {j: int(np.count_nonzero(mask(j) & trials)) for j in who}
        who = [j for j in who if n[j] >= max(n.values()) / 2]
    # (a column with two rows per value numbers something else, such as the trials, when another
    # has the rows of a participant: "id" beside "Parti_ID")
    if any(n_rows / k[j] >= _TASK_MIN_TRIALS for j in who):
        who = [j for j in who if n_rows / k[j] >= 3]
    weak = _matches(_TASK_PARTICIPANT_WEAK_RE, [low[j] for j in who])
    who = [j for j, w in zip(who, weak, strict=True) if not w] or who
    return max(who, key=lambda j: k[j], default=None), per_participant
