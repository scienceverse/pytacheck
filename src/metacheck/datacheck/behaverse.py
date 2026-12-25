"""Trial-level data as Behaverse ``trial`` documents (port of ``R/behaverse-convert.R``).

Software that runs experiments writes one row per trial: the participant, the stimulus, the
response, the response time. :func:`convert_behaverse` brings such a file to one form, the
``trial`` schema of the Behaverse data model (version 26.0608), whatever wrote it: a table that
has Behaverse's own columns, Inquisit (``.iqdat``), E-Prime (the text export) or jsPsych (CSV).
Behaverse gives times in seconds; those three programs write milliseconds, which are converted.
"""

from __future__ import annotations

import csv
import io
import math
import os
import re
import unicodedata
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import pandas as pd

from metacheck._r import r_sorted, trimws
from metacheck._values import as_float, as_str

__all__ = ["convert_behaverse"]

Row = dict[str, Any]


@dataclass
class _Source:
    """What one trial-level file holds: its Response rows by instrument."""

    format: str
    fidelity: str
    rows: dict[str, list[Row]]
    names: dict[str, str]  # each instrument's name as the file writes it


def convert_behaverse(
    path: str | os.PathLike[str], study_name: str = "unknown"
) -> dict[str, dict[str, Any]]:
    """Convert a file of trials to Behaverse documents (port of ``convert_behaverse()``).

    Reads a table with Behaverse's own columns, an Inquisit ``.iqdat`` file, an E-Prime text
    export or a jsPsych CSV file. *study_name* is written in every row.

    Returns one ``TrialData`` document per instrument (task) in the file, by the instrument's
    key: a dict with ``Instrument`` (one row), ``Response`` (one row per trial),
    ``metacheck:sourceFormat`` and ``metacheck:fidelity``, which
    :func:`~metacheck.behaverse_validate` accepts. Times are in seconds. Fields that the schema
    requires and the file does not have get a neutral value (``agent_id`` ``"unknown"``,
    ``trial_start_datetime`` ``"1970-01-01T00:00:00Z"``); others are left out. The result is empty
    for a file that is none of these formats. Raises ``FileNotFoundError`` for a missing file.
    """
    if not os.path.isfile(path):
        raise FileNotFoundError(f"File not found: {os.fspath(path)}")
    source = _bh_read_file(path, study_name)
    if source is None:
        return {}
    return {
        key: _trialdata(rows, key, source.names[key], source) for key, rows in source.rows.items()
    }


# -----------------------------------------------------------------------------
# Building a document
# -----------------------------------------------------------------------------


def _bh_instrument_key(name: Any) -> str:
    """The key of an instrument: its name in lower case, words joined by ``_``.

    Port of ``.bh_instrument_key()``. A leading ``x_`` goes (Behaverse exports one questionnaire as
    ``bfi-2`` and ``x_bfi2``). Letters of every script are kept.
    """
    text = unicodedata.normalize("NFC", as_str(name) or "").strip().lower().removeprefix("x_")
    return re.sub(r"[\W_]+", "_", text).strip("_") or "unknown"


#: the order in which metacheck writes the fields that a row need not have
_OPTIONAL_FIELDS = (
    "stimulus_description",
    "stimulus_onset",
    "response_option_index",
    "response_description",
    "response_numeric",
    "response_time",
    "response_initiation_time",
    "response_validation_time",
    "input_count",
    "correct",
    "accuracy",
    "score",
    "instrument_repetition",
    "additional_measures",
)


def _response_row(number: int, key: str, study_name: str | None, found: Mapping[str, Any]) -> Row:
    """One Behaverse Response row: what the file has (*found*), over the required fields' defaults.

    Port of ``.bh_response_row()``; *number* counts the rows of the instrument from 1.
    """
    row: Row = {
        "response_id": str(number),
        "study_name": study_name if study_name and trimws(study_name) else "unknown",
        "agent_id": "unknown",
        "session_id": 1,
        "instrument_id": key,
        "multitask_type": "single_task",
        "block_index": 1,
        "block_type": "questionnaire",
        "transformation_name": "identity",
        "trial_index": str(number),
        "trial_start_datetime": "1970-01-01T00:00:00Z",
        "stimulus_id": number,
        "stimulus_type": "stimulus",
    }
    row.update((field, value) for field, value in found.items() if value is not None)
    return row


def _trialdata(rows: list[Row], key: str, name: str, source: _Source) -> dict[str, Any]:
    """The document of one instrument (port of ``.bh_trialdata()``)."""
    return {
        "Instrument": [{"instrument_id": key, "timeline_id": key, "block_id": key, "name": name}],
        "Response": rows,
        "metacheck:sourceFormat": source.format,
        "metacheck:fidelity": source.fidelity,
    }


def _source(
    format: str,
    fidelity: str,
    study_name: str | None,
    instruments: Sequence[str | None],
    fields: Mapping[str, Sequence[Any]],
) -> _Source:
    """The rows of a file by instrument, from the instrument of each row and the columns it has."""
    key_of = {name: _bh_instrument_key(name) for name in dict.fromkeys(instruments)}
    names: dict[str, str] = {}
    for name, key in key_of.items():
        names.setdefault(key, name or key)
    rows: dict[str, list[Row]] = {key: [] for key in r_sorted(list(names))}
    fields = {f: fields[f] for f in _OPTIONAL_FIELDS if f in fields} | dict(fields)
    for name, *values in zip(instruments, *fields.values(), strict=True):
        key = key_of[name]
        found = dict(zip(fields, values, strict=True))
        rows[key].append(_response_row(len(rows[key]) + 1, key, study_name, found))
    return _Source(format, fidelity, rows, names)


# -----------------------------------------------------------------------------
# Reading a table
# -----------------------------------------------------------------------------


def _number(x: Any, decimal_comma: bool = False) -> float | None:
    """A cell as a number; ``None`` when it is blank, ``NA`` or no (finite) number."""
    value = as_float(x)
    if value is None and decimal_comma and isinstance(x, str):
        value = as_float(x.replace(",", "."))
    return value if value is not None and math.isfinite(value) else None


def _whole(value: float | None) -> float | None:
    """A whole number as an ``int`` (the schema's type for indices and counts)."""
    return int(value) if value is not None and value.is_integer() else value


def _seconds(milliseconds: float | None) -> float | None:
    """A response time that a program wrote in milliseconds. A negative one is a program's code
    for no response (``-1`` in older versions of jsPsych)."""
    return None if milliseconds is None or milliseconds < 0 else round(milliseconds / 1000, 9)


_FLAGS = {"1": True, "0": False, "true": True, "false": False, "t": True, "f": False}


@dataclass
class _Table:
    """The columns of a delimited file as text, ``None`` for a blank or ``NA`` cell.

    Nothing is converted on reading, so that a participant called ``007`` and a response with the
    key ``T`` stay what they are. A column the file does not have reads as blank.
    """

    columns: dict[str, list[str | None]]
    n_rows: int
    decimal_comma: bool = False

    def raw(self, name: str) -> list[str | None]:
        """The cells as they are."""
        return self.columns.get(name) or [None] * self.n_rows

    def text(self, name: str) -> list[str | None]:
        """The cells that say something: one of only spaces is blank."""
        return [c if c and trimws(c) else None for c in self.raw(name)]

    def label(self, name: str) -> list[str | None]:
        """The cells as text; numbers as R writes them (``1.0`` as ``1``) in a column of numbers."""
        cells = self.text(name)
        numbers = [_number(c) for c in cells]
        if any((n is None) != (c is None) for n, c in zip(numbers, cells, strict=True)):
            return cells
        return [as_str(_whole(n)) for n in numbers]

    def number(self, name: str) -> list[float | None]:
        return [_number(c, self.decimal_comma) for c in self.text(name)]

    def whole(self, name: str) -> list[float | None]:
        return [_whole(n) for n in self.number(name)]

    def seconds(self, name: str) -> list[float | None]:
        return [_seconds(n) for n in self.number(name)]

    def flag(self, name: str) -> list[bool | None]:
        return [_FLAGS.get((c or "").strip().lower()) for c in self.label(name)]


def _read_table(path: str | os.PathLike[str], sep: str | None = None) -> _Table | None:
    """A delimited file with a header line; ``None`` when it holds no table with rows.

    UTF-8, UTF-16 and Latin-1 are read (:func:`~metacheck.text_peek`). Without *sep* the header
    line decides between comma, tab and semicolon.
    """
    from metacheck.datacheck.files import text_peek

    text = "\n".join(text_peek(path, math.inf)).lstrip("\n")
    header = text.partition("\n")[0]
    if sep is None:
        sep = max(",\t;", key=header.count)
    try:
        try:
            frame, width = _cells(text, sep)
        except pd.errors.ParserError:  # a quote that opens and never closes is text
            frame, width = _cells(text, sep, quoting=csv.QUOTE_NONE)
    except ValueError:  # no row, or no text of rows and columns
        return None
    columns = [
        [c if isinstance(c, str) and c not in ("", "NA") else None for c in frame[j].iloc[1:]]
        for j in frame
    ]
    # one cell more than names: the rows end in a separator, or R wrote the names of the rows
    # before the first column
    first = 1 if len(columns) > width and any(columns[width]) else 0
    named: dict[str, list[str | None]] = {}
    for j, name in enumerate(frame.iloc[0, :width]):
        named.setdefault(str(name), columns[j + first])
    return _Table(named, len(frame) - 1, sep == ";")


def _cells(text: str, sep: str, **options: Any) -> tuple[pd.DataFrame, int]:
    """The cells of a delimited text, the names in the first row, and the number of names.

    The frame has one column more than names when the first row of data has one cell more; what
    a row has beyond that is left out.
    """

    def read(**rows: Any) -> pd.DataFrame:
        frame: pd.DataFrame = pd.read_csv(
            io.StringIO(text), sep=sep, header=None, dtype=object, keep_default_na=False,
            **options, **rows,
        )  # fmt: skip
        return frame

    width = read(nrows=1).shape[1]
    more = read(skiprows=1, nrows=1).shape[1] == width + 1
    columns = range(width + more)
    return read(names=columns, usecols=columns, index_col=False), width


# -----------------------------------------------------------------------------
# The formats
# -----------------------------------------------------------------------------


def _bh_read_file(path: str | os.PathLike[str], study_name: str | None) -> _Source | None:
    """The trials of a file by instrument, or ``None`` for no trial-level format.

    Port of ``.bh_read_file()``. E-Prime is recognised by its text, the others by their columns.
    """
    from metacheck.datacheck.checks import (
        _eprime_is_export,
        data_check_is_behaverse,
        data_check_is_inquisit,
        data_check_is_jspsych,
    )

    extension = os.path.splitext(path)[1].lower()
    if extension in (".txt", ".edat", ".edat2") and _eprime_is_export(path):
        return _read_eprime(_bh_parse_eprime(path), study_name)
    table = _read_table(path, "\t" if extension == ".iqdat" else None)
    if table is None:
        return None
    header = pd.DataFrame(columns=list(table.columns))
    if data_check_is_behaverse(header) and "instrument_id" in table.columns:
        return _read_behaverse(table, study_name)
    if data_check_is_inquisit(header):
        return _read_inquisit(table, study_name)
    if data_check_is_jspsych(header):
        return _read_jspsych(table, study_name, os.path.splitext(os.path.basename(path))[0])
    return None


def _read_behaverse(table: _Table, study_name: str | None) -> _Source:
    """A table with the columns of Behaverse's Response rows (port of ``.bh_read_behaverse()``).

    Every column that the schema has is taken over, with the type that the schema gives it.
    """
    from metacheck.datacheck.behaverse_validate import field_types

    read: dict[str, Callable[[str], Sequence[Any]]] = {
        "string": table.label,
        "integer": table.whole,
        "number": table.number,
        "boolean": table.flag,
    }
    fields: dict[str, Sequence[Any]] = {
        field: read[types[0]](field)
        for field, types in field_types("Response").items()
        if field in table.columns and types[0] in read and field != "instrument_id"
    }
    fields.update((f, table.text(f)) for f in ("agent_id", "response_id") if f in fields)
    fields.setdefault("instrument_repetition", table.whole("iteration"))
    if study_name != "unknown":
        fields.pop("study_name", None)
    return _source(
        "behaverse",
        "Native Behaverse tidy long form; Response channels mapped directly.",
        study_name,
        table.text("instrument_id"),
        fields,
    )


def _read_inquisit(table: _Table, study_name: str | None) -> _Source:
    """An Inquisit data file; a block's code names the instrument (port of ``.bh_read_inquisit()``)."""
    table = replace(table, columns={n.lower(): c for n, c in table.columns.items()})
    return _source(
        "inquisit",
        "Inquisit .iqdat; latency mapped to response_time.",
        study_name,
        table.text("blockcode"),
        {
            "agent_id": table.text("subject"),
            "block_index": table.whole("blocknum"),
            "block_type": table.text("blockcode"),
            "transformation_name": table.text("trialcode"),
            "trial_index": table.label("trialnum"),
            "stimulus_description": table.label("stimulusitem1"),
            "stimulus_onset": table.seconds("stimulusonset1"),
            "response_description": table.label("response"),
            "response_time": table.seconds("latency"),
            "correct": table.flag("correct"),
        },
    )


def _read_jspsych(table: _Table, study_name: str | None, stem: str) -> _Source:
    """A jsPsych data file (port of ``.bh_read_jspsych()``).

    The ``task`` column names the instrument of each row. A file without one is one instrument,
    known by the kinds of trials it has and not by the file's name: that is mostly the name of a
    participant, and the files of all participants of one experiment belong together.
    """
    kinds = table.label("trial_type")
    names: dict[str, str] = {}
    if "task" in table.columns:
        tasks = table.label("task")  # a row without a task belongs to that of the first row
        instruments = [_bh_instrument_key(t or tasks[0]) for t in tasks]
    else:
        name = re.sub(r"[_.-]?data$", "", stem)
        found = r_sorted(list({k for k in kinds if k is not None}))
        key = _bh_instrument_key("|".join(found) or name)
        names = {key: name} if found else {}
        instruments = [key] * table.n_rows
    # the rows are numbered over the file, also when it has several tasks
    numbers = range(1, table.n_rows + 1)
    agents = zip(table.text("participant_id"), table.text("subject"), strict=True)
    trials = zip(table.label("trial_index"), numbers, strict=True)
    answers = zip(table.label("response"), table.raw("response"), strict=True)
    source = _source(
        "jspsych",
        "jsPsych; rt mapped to response_time (empty on non-response screens).",
        study_name,
        instruments,
        {
            "response_id": [str(n) for n in numbers],
            "agent_id": [participant or subject for participant, subject in agents],
            "block_type": kinds,
            "transformation_name": kinds,
            "trial_index": [trial or str(n) for trial, n in trials],
            "stimulus_id": numbers,
            "stimulus_description": table.label("stimulus"),
            "response_description": [text or raw for text, raw in answers],  # " " is the space bar
            "response_time": table.seconds("rt"),
            "correct": table.flag("correct"),
        },
    )
    source.names.update(names)
    return source


_EPRIME_FIELD = re.compile(r"([A-Za-z0-9_.]+):\s*(.*)")
_EPRIME_FRAME = re.compile(r"\*\*\*\s*LogFrame (Start|End)")


def _bh_parse_eprime(path: str | os.PathLike[str]) -> dict[str, Any]:
    """The fields of an E-Prime text export (port of ``.bh_parse_eprime()``).

    Returns ``header``, the fields of the block at the top (Subject, Experiment, ...),
    ``trials``, those of each log frame that has any, and ``levels``, how deep each of these
    frames is nested: 1 is the session, 2 a block or a trial, 3 a trial, as the experiment was
    built. E-Prime writes a frame when it ends, so a block's frame follows those of its trials.
    """
    from metacheck.datacheck.files import text_peek

    header: dict[str, str] = {}
    trials: list[dict[str, str]] = []
    levels: list[int | None] = []
    level: int | None = None
    in_header = True
    frame: dict[str, str] | None = None

    def close() -> None:
        if frame:
            trials.append(frame)
            levels.append(level)

    for line in map(str.strip, text_peek(path, math.inf)):
        if in_header and "Header End" in line:
            in_header = False
        marker = _EPRIME_FRAME.search(line)
        if marker:
            if marker[1] == "End":
                close()
            frame = {} if marker[1] == "Start" else None
            continue
        field = _EPRIME_FIELD.fullmatch(line)
        if field is None:
            continue
        if in_header:
            header[field[1]] = field[2]
        if frame is not None:
            frame[field[1]] = field[2]
        elif field[1] == "Level" and field[2].isdecimal():
            level = int(field[2])
    close()
    return {"header": header, "trials": trials, "levels": levels}


def _eprime_response(frame: Mapping[str, str]) -> dict[str, str]:
    """The response of an E-Prime log frame: ``RT``, ``RESP``, ``ACC``, ... of one of its objects.

    Each object that can take a response (a fixation cross, the stimulus, a rating) logs these
    under its own name (``Stimulus.RT``). The trial's response is that of the first object that
    has a correct response to compare with, else of the first that was answered, else of the
    first one.
    """
    objects: dict[str, dict[str, str]] = {}
    for field, value in frame.items():
        name, dot, what = field.rpartition(".")
        if dot:
            objects.setdefault(name, {})[what] = value
    logged = [
        o for o in objects.values() if not o.keys().isdisjoint(("RT", "RTTime", "RESP", "ACC"))
    ]
    for wanted in ("CRESP", "RESP"):
        for found in logged:
            if found.get(wanted):
                return found
    return logged[0] if logged else {}


def _eprime_seconds(response: Mapping[str, str]) -> float | None:
    """The response time, from ``RT`` or the clock times. E-Prime writes 0 for no response."""
    time = _number(response.get("RT"))
    if time is None:
        end, onset = _number(response.get("RTTime")), _number(response.get("OnsetTime"))
        if end and onset is not None:
            time = end - onset
    return _seconds(time) if time else None


def _read_eprime(parsed: Mapping[str, Any], study_name: str | None) -> _Source | None:
    """The trials of an E-Prime export (port of ``.bh_read_eprime()``).

    The frames of the session and of a block that has trials are no trials, unless they hold a
    response of their own.
    """
    header = parsed["header"]
    levels = parsed["levels"]
    trials: list[tuple[dict[str, str], dict[str, str]]] = []
    for frame, level, before in zip(parsed["trials"], levels, [None, *levels], strict=False):
        response = _eprime_response(frame)
        holds_others = level == 1 or (level and before and before > level)
        if not holds_others or response.get("RESP") or _eprime_seconds(response) is not None:
            trials.append((frame, response))
    if not trials:
        return None
    n = len(trials)

    def field(*names: str) -> list[str | None]:
        return [next((f[name] for name in names if f.get(name)), None) for f, _ in trials]

    return _source(
        "eprime",
        "E-Prime text export; response_time from <obj>.RT or RTTime-OnsetTime.",
        study_name,
        [header.get("Experiment") or "eprime"] * n,
        {
            "agent_id": [header.get("Subject") or None] * n,
            "session_id": [_whole(_number(header.get("Session")))] * n,
            "block_index": [_whole(_number(b)) for b in field("Block", "BlockWB")],
            "block_type": field("Running"),
            "transformation_name": field("Procedure"),
            "stimulus_type": field("stimulus_TYPE", "trial_TYPE"),
            "stimulus_description": field("image", "stimulus"),
            "response_description": [r.get("RESP") or None for _, r in trials],
            "response_time": [_eprime_seconds(r) for _, r in trials],
            "correct": [_FLAGS.get(r.get("ACC", "")) for _, r in trials],
        },
    )


def _bh_is_machinery_col(col_names: Sequence[Any], format: str | None) -> list[bool]:
    """Which columns a program for experiments adds for itself (port of ``.bh_is_machinery_col()``).

    *format* is the program (``"jspsych"``, ``"inquisit"``, ``"psychopy"``, ``"behaverse"``).
    metacheck has this list twice; pytacheck has the one that ``codebook_check`` uses.
    """
    from metacheck.modules._codebook import _paradata_platform_col

    return _paradata_platform_col(col_names, format)
