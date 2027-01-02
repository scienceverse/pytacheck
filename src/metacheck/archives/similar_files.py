"""Groups of similar files, of which only a sample is opened (port of ``R/similar-files.R``, #864).

A deposit can hold hundreds of files of one kind: one per participant, per
session or per trial block. Opening each to see what it holds costs a request
each, and on the OSF's file server a request costs about 2 seconds.

Files are similar when they are in the same repository, the same OSF component
(``osf_node``, when the listing has it) and the same folder, have the same
extension -- for an archive also the extension before it, so ``"l1_1.edf.zip"``
and ``"l1_1.asc.zip"`` make two groups -- and a size within a factor
``size_factor`` of the group's median. A group needs at least ``min_n`` files.
Of each group a sample is opened (the first, middle and last file by path);
when the sample agrees, the other files are taken to hold the same and are not
opened.

The folder is first the top folder (the first part of ``file_path``), so that
the files of a deposit with one folder per participant make one group. When
that sample disagrees, the group is split by the folder each file is in, and
each folder of at least ``min_n`` such files is sampled on its own. What
"agrees" means depends on what is read: :func:`_zip_sample_similar` for zips
(``repo_check``), :func:`_data_sample_similar` for data files (``data_check``).

Of the data files that are on disk the first rows of each are read, and those with
the same columns are sampled wherever they lie (:func:`_data_similar_on_disk`).
"""

from __future__ import annotations

import math
import os
import re
import statistics
import warnings
from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Any

from metacheck._r import r_round, r_sort_key, sub
from metacheck._values import as_float, is_missing
from metacheck.datacheck._strings import file_ext1

if TYPE_CHECKING:
    import pandas as pd

_INNER_EXT_RE = re.compile(r"^[a-z0-9]{1,5}$")
_WORD_RE = re.compile(r"[a-z]{2,}")
_TAB_TXT_RE = re.compile(r"[.](txt|iqdat)$", re.IGNORECASE)


def _basename(path: Any) -> str:
    """R ``basename()`` of one path (trailing slashes dropped; missing -> ``""``)."""
    if is_missing(path):
        return ""
    s = str(path).replace("\\", "/") if os.sep == "\\" else str(path)
    s = s.rstrip("/")
    return s.rsplit("/", 1)[-1]


def _r_dirname(path: Any) -> str:
    """R ``dirname()``: ``"."`` for a bare name, trailing slashes ignored."""
    if is_missing(path):
        return ""
    s = str(path).rstrip("/") or "/"
    d = os.path.dirname(s)
    return d if d else "."


def _sans_ext(name: str) -> str:
    """R ``tools::file_path_sans_ext()`` of one file name."""
    return str(sub(r"([^.]+)\.[[:alnum:]]+$", r"\1", name))


def _spread_positions(n: int, m: int) -> list[int]:
    """0-based indices matching R's ``unique(round(seq(1, n, length.out = min(m, n)))) - 1``."""
    if n <= 0 or m <= 0:
        return []
    count = min(m, n)
    if count == 1:
        return [0]
    out: list[int] = []
    seen: set[int] = set()
    for t in range(count):
        pos = int(r_round(1.0 + t * (n - 1) / (count - 1))) - 1
        if pos not in seen:
            seen.add(pos)
            out.append(pos)
    return out


def _similar_ext(name: Any) -> list[str]:
    """Port of ``R/similar-files.R::.similar_ext()``: the extension that groups a file.

    The last extension, and for a name with two (such as ``"x.edf.zip"``) the
    one before it too, when that one is short enough to be an extension
    (letters and digits, at most 5).
    """
    if name is None:
        return []
    items = [name] if isinstance(name, str) else list(name)
    out: list[str] = []
    for raw in items:
        if is_missing(raw):
            out.append("")
            continue
        base = _basename(str(raw)).lower()
        ext = file_ext1(base)
        inner = file_ext1(_sans_ext(base))
        if ext and _INNER_EXT_RE.match(inner):
            out.append(f"{inner}.{ext}")
        else:
            out.append(ext)
    return out


def _similar_name_words(name: Sequence[Any]) -> list[str]:
    """Port of ``R/similar-files.R::.similar_name_words()``: recurring words in file names.

    A folder can hold different tables side by side, told apart only by their
    names (``"..._optimal.csv"`` beside ``"..._error_util.csv"``). Files are
    grouped further by the words (runs of 2 or more letters) of their names
    that occur in at least a quarter of the group's names and in at least 2 of
    them. A word of 2 letters counts only where it stands on its own.
    """
    items = list(name)
    n = len(items)
    if n == 0:
        return []
    stems = [_sans_ext(_sans_ext(_basename(x))).lower() for x in items]
    toks = [set(_WORD_RE.findall(s)) for s in stems]
    n_alone: dict[str, int] = {}
    for tok_set in toks:
        for w in tok_set:
            n_alone[w] = n_alone.get(w, 0) + 1
    cand = [w for w, cnt in n_alone.items() if cnt >= 2]
    if not cand:
        return [""] * n
    threshold = max(2.0, n / 4.0)
    common: list[str] = []
    has: dict[str, list[bool]] = {}
    for w in cand:
        if len(w) >= 3:
            hits = [w in s for s in stems]
        else:
            hits = [w in t for t in toks]
        if sum(hits) >= threshold:
            common.append(w)
            has[w] = hits
    if not common:
        return [""] * n
    common.sort(key=r_sort_key)
    return [" ".join(w for w in common if has[w][i]) for i in range(n)]


def _similar_groups(
    files: pd.DataFrame,
    rows: Sequence[int] | None = None,
    min_n: int = 10,
    size_factor: float = 3,
    folder: str = "top",
) -> list[int | None]:
    """Port of ``R/similar-files.R::.similar_groups()``: group number per row of *files*.

    ``None`` for a row in no group. Only the 0-based rows in *rows* are
    grouped. *files* needs ``file_name`` and ``file_size``, and is grouped
    further by ``repo_url``, ``osf_node`` and folder of ``file_path`` where it
    has them: the top folder (``folder="top"``) or the folder the file is in
    (``folder="dir"``).
    """
    if folder not in ("top", "dir"):
        raise ValueError(f"'folder' must be 'top' or 'dir', not {folder!r}")
    n_total = len(files)
    out: list[int | None] = [None] * n_total
    row_idx = list(range(n_total)) if rows is None else list(rows)
    if not row_idx:
        return out

    def col(col_name: str) -> list[str]:
        if col_name not in files.columns:
            return [""] * len(row_idx)
        vals = files[col_name].tolist()
        return ["" if is_missing(vals[r]) else str(vals[r]) for r in row_idx]

    paths = [re.sub(r"^/+", "", p) for p in col("file_path")]
    if folder == "top":
        where = [p.split("/", 1)[0] if "/" in p else "" for p in paths]
    else:
        where = [p.rsplit("/", 1)[0] if "/" in p else "" for p in paths]
    names = col("file_name")
    exts = _similar_ext(names)
    repos = col("repo_url")
    nodes = col("osf_node")
    keys = [f"{r}\r{o}\r{w}\r{e}" for r, o, w, e in zip(repos, nodes, where, exts, strict=True)]
    if "file_size" in files.columns:
        raw_sizes = files["file_size"].tolist()
        sizes = [math.nan if (v := as_float(raw_sizes[r])) is None else v for r in row_idx]
    else:
        sizes = [math.nan] * len(row_idx)

    g = 0
    seen_keys = list(dict.fromkeys(k for k, e in zip(keys, exts, strict=True) if e))
    for k in seen_keys:
        i = [pos for pos, kv in enumerate(keys) if kv == k]
        if len(i) < min_n:
            continue
        non_na = [sizes[pos] for pos in i if not math.isnan(sizes[pos])]
        if not non_na:
            continue
        med = statistics.median(non_na)
        if not math.isfinite(med) or med <= 0:
            continue
        low = med / size_factor
        high = med * size_factor
        i = [pos for pos in i if math.isfinite(sizes[pos]) and low <= sizes[pos] <= high]
        if len(i) < min_n:
            continue
        words = _similar_name_words([names[pos] for pos in i])
        for w in dict.fromkeys(words):
            j = [pos for pos, ww in zip(i, words, strict=True) if ww == w]
            if len(j) < min_n:
                continue
            g += 1
            for pos in j:
                out[row_idx[pos]] = g
    return out


def _in_similar_group(files: pd.DataFrame, rows: Sequence[int]) -> list[bool]:
    """Port of ``R/similar-files.R::.in_similar_group()``: which of the 0-based *rows* are in a
    group of which :func:`_similar_plan` opens a sample, by top folder or by the folder each
    file is in."""
    if len(rows) < 10:
        return [False] * len(rows)
    top = _similar_groups(files, rows, folder="top")
    own = _similar_groups(files, rows, folder="dir")
    return [top[i] is not None or own[i] is not None for i in rows]


def _is_sampled_kind(files: pd.DataFrame) -> list[bool]:
    """Port of ``R/similar-files.R::.is_sampled_kind()``: the files of a listing that data_check
    samples when there are many: tables of data, and text files, which can hold one."""
    from metacheck.archives.zip_peek import _is_readable_archive
    from metacheck.datacheck.files import data_classify_files, data_format

    n = len(files)
    if not n:
        return []

    def column(name: str) -> list[str | None] | None:
        if name not in files.columns:
            return None
        return [None if is_missing(v) else str(v) for v in files[name].tolist()]

    paths = column("file_path")
    names = column("file_name") or [None if p is None else _basename(p) for p in paths or []]
    types = column("data_type") or data_classify_files(
        names, paths or names, group=column("repo_url") or [None] * n
    )
    formats = column("data_format") or data_format([file_ext1(x or "").lower() for x in names])
    return [
        ((t == "data" and fmt == "tabular") or (x is not None and bool(_TAB_TXT_RE.search(x))))
        and not archive
        for x, t, fmt, archive in zip(
            names, types, formats, _is_readable_archive(names), strict=True
        )
    ]


#: The files :func:`_program_record` looks at: JSON, ``.log`` and checksum files
_PROGRAM_RECORD_RX = re.compile(
    r"[.](json|jsonl|ndjson|log|md5|sha1|sha224|sha256|sha384|sha512)\Z", re.IGNORECASE
)
_SUM = r"([0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{56}|[0-9a-f]{64}|[0-9a-f]{96}|[0-9a-f]{128})"
#: ``<checksum>  <file>``, only a checksum, or ``SHA256 (<file>) = <checksum>``
_CHECKSUM_LINE_RX = re.compile(
    rf"^\s*{_SUM}(\s+\S.*)?$|^[A-Z0-9-]+ ?\(.+\) ?= ?{_SUM}\s*$", re.IGNORECASE | re.ASCII
)
_CHECKSUM_RX = re.compile(
    r"(sha[0-9]+[:-]|md5[:-])?([0-9a-f]{32}|[0-9a-f]{40}|[0-9a-f]{64}|[0-9a-f]{128})\Z"
)
_LOG_LEVELS = frozenset(
    ["trace", "debug", "info", "notice", "warn", "warning", "error", "critical", "fatal"]
)
#: The events only the log of an AI assistant has
_ASSISTANT_STEP_RX = re.compile(
    r"(assistant|tool[_-](use|result|call)s?|(thread|turn|item)[.](started|updated|completed|failed)"
    r"|response_item|event_msg|session_meta|turn_context)\Z"
)
_ASSISTANT_OTHER = frozenset(
    [
        *("user", "system", "summary", "progress", "attachment", "queue-operation"),
        "file-history-snapshot",
    ]
)
_NO_PATH_RX = re.compile(r"\s|^[a-z]+://")
_PATH_RX = re.compile(r"[/\\]|[.][A-Za-z0-9]{1,8}\Z")
#: a full path on a computer
_FULL_PATH_RX = re.compile(r"(/|[A-Za-z]:[/\\])[^/\\]+[/\\]")


def _program_record(path: str | None, max_bytes: float = 20 * 1024**2) -> str | None:
    """Port of ``R/similar-files.R::.program_record()``: whether a file is a record that a program
    kept of its own run and that holds no data.

    ``"log"`` for a log of events, ``"file list"`` for a list of files, ``"checksums"`` for the
    checksums of files, ``None`` for any other file and when this is not certain. JSON files,
    ``.log`` files and checksum files are looked at. Used to leave out groups of such files the code
    names, of which one repository can hold thousands
    (:func:`metacheck.repro.layout._repro_leave_out_records`). A mistake here keeps a script from
    being tried, so a file counts only when nothing speaks for data:

    * a log has records with different fields, most of which name an event only a program's log has
      (a step of an AI assistant), or records that all have a level such as "info" and a message. No
      field of a record (with a level, nor of an object in it) holds a number other than times,
      sizes, counts, costs and identifiers. The log of an experiment ("trial_started", "response")
      names other events;
    * a list of files has records that each hold a path and a checksum, or a full path on a computer
      and, in most of them, a second path, and no other number.

    Settings and results of single runs do not count: a script can count them. The extension .log
    says nothing: PsychoPy and Presentation also give it to the recording of an experiment (see
    :func:`_text_program_log`).
    """
    from metacheck.codecheck.core import _json_load
    from metacheck.repro.core import _read_utf8_lines

    if path is None or not os.path.isfile(path) or not _PROGRAM_RECORD_RX.search(path):
        return None
    size = os.path.getsize(path)
    if size == 0 or size > max_bytes:
        return None
    try:
        lines = [x for x in _read_utf8_lines(path) if x.strip(" \t\r\n")]
    except OSError:
        return None
    if not lines:
        return None
    ext = file_ext1(path).lower()
    if ext == "log":
        return "log" if _text_program_log(lines) else None
    if "json" not in ext:
        return "checksums" if all(_CHECKSUM_LINE_RX.search(x) for x in lines) else None
    x: Any
    if ext == "json":
        x = _json_load("\n".join(lines))
    else:
        # one record per line; of a long file, 300 lines spread evenly
        x = [_json_load(lines[i]) for i in _spread_positions(len(lines), 300)]
    if not isinstance(x, dict | list) or not x:
        return None
    records: list[dict[str, Any]] = (
        x if isinstance(x, list) and all(isinstance(r, dict) and r for r in x) else []
    )

    if len(records) > 1:

        def text_of(field: str) -> list[str | None]:
            return [v.lower() if isinstance(v := r.get(field), str) else None for r in records]

        level = text_of("level")
        if all(v is None for v in level):
            level = text_of("severity")
        levels = all(
            (isinstance(r.get("message"), str) or isinstance(r.get("msg"), str))
            and v in _LOG_LEVELS
            for r, v in zip(records, level, strict=True)
        )
        kinds = text_of("type")
        step = [v is not None and bool(_ASSISTANT_STEP_RX.match(v)) for v in kinds]
        # (a conversation that is the data of a study has the same fields in each record, "type"
        # and "text")
        steps = (
            (len({frozenset(r) for r in records}) > 1 or "session_meta" in kinds)
            and None not in kinds
            and any(step)
            and sum(a or v in _ASSISTANT_OTHER for a, v in zip(step, kinds, strict=True))
            > len(records) / 2
        )
        if (levels and _json_only_bookkeeping(records, depth=2)) or (
            steps and _json_only_bookkeeping(records, depth=1)
        ):
            return "log"

    lists: list[list[dict[str, Any]]] = []
    if records:
        lists = [records]
    elif isinstance(x, dict):
        lists = [
            v
            for v in x.values()
            if isinstance(v, list) and v and all(isinstance(r, dict) and r for r in v)
        ]

    def of_file(r: dict[str, Any]) -> int:
        """2 for a path with a checksum or a second path, 1 for a full path, else 0"""
        texts = [v for v in r.values() if isinstance(v, str)]
        paths = [v for v in texts if _PATH_RX.search(v) and not _NO_PATH_RX.search(v)]
        if paths and any(_CHECKSUM_RX.match(v) for v in texts):
            return 2
        return min(len(paths), 2) if any(_FULL_PATH_RX.match(v) for v in paths) else 0

    def file_list(records: list[dict[str, Any]]) -> bool:
        n = [of_file(r) for r in records]
        return all(n) and sum(v == 2 for v in n) / len(n) >= 0.8

    if lists and all(file_list(v) for v in lists) and _json_only_bookkeeping(x):
        return "file list"
    return None


_LOG_ENTRY = (
    r"^\s*\[?[0-9]{4}[-/][0-9]{2}[-/][0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2})?([.,][0-9]+)?"
    r"(Z|\s?[+-][0-9]{2}:?[0-9]{2})?\]?[\s:|,-]+(\S+[\s:|-]+){0,2}?\[?"
)
_LOG_ENTRY_RX = re.compile(
    _LOG_ENTRY + r"(TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|CRITICAL|FATAL)\b\]?", re.ASCII
)
_LOG_PROBLEM_RX = re.compile(_LOG_ENTRY + r"(WARN|WARNING|ERROR|CRITICAL|FATAL)\b", re.ASCII)
#: a decimal number, or "name = number"
_LOG_VALUE_RX = re.compile(r"(^|[^0-9.A-Za-z])-?[0-9]*[.][0-9]+($|[^0-9.])|[=:]\s*-?[0-9]")


def _text_program_log(lines: Sequence[str]) -> bool:
    """Port of ``R/similar-files.R::.text_program_log()``: whether the lines of a .log file are the
    log of a program without data.

    Each entry begins with a calendar date, a time and, among the next words, a level such as "INFO"
    or "ERROR". The recording of an experiment has other lines (PsychoPy: "5.2574 WARNING ...", with
    the seconds since the start, and the levels EXP and DATA; Presentation: a table). An entry that
    is not a warning or an error holds no decimal number and no "name = number", which could be the
    result of a simulation ("INFO epoch 3 loss=0.23"), and lines that are not an entry only follow a
    warning or an error, as its details.
    """
    problem: bool | None = None  # whether the entry the line belongs to is a warning or an error
    for line in lines:
        line = line.removeprefix("\ufeff")
        entry = _LOG_ENTRY_RX.match(line)
        if entry:
            problem = bool(_LOG_PROBLEM_RX.match(line))
            if not problem and _LOG_VALUE_RX.search(line[entry.end() :]):
                return False
        elif not problem:  # before the first entry, or below one that is not a problem
            return False
    return problem is not None


_BOOKKEEPING_RX = re.compile(
    r"(^|_)(tokens?|time|timestamp|ts|date|started|finished|created|updated|elapsed|duration|"
    r"timeout|ms|ns|secs?|seconds|size|bytes|lines?|offset|limit|port|pid|uid|gid|mode|version|"
    r"attempts?|retries|retry|exit|code|seq|index|idx|id|uuid|depth|requests?|calls?|count|"
    r"ordinal|cost)(_|$)"
)
_NUMBER_TEXT_RX = re.compile(r"\s*-?[0-9]*[.]?[0-9]+([eE][-+]?[0-9]+)?\s*\Z")


def _json_only_bookkeeping(x: Any, depth: float = math.inf) -> bool:
    """Port of ``R/similar-files.R::.json_only_bookkeeping()``: whether every number in *x*, a
    parsed JSON value, stands in a field that says when, how long, how large, how many or which one
    ("mtime_ns", "size", "total_tokens", "exit_code", "line").

    A number written as text counts as a number. With *depth*, only the numbers in the fields of
    each record of *x* (1) and in the objects directly in it (2) are looked at: a log holds whole
    settings files and tool descriptions further down.
    """

    def ok(z: Any, key: str, level: int) -> bool:
        if isinstance(z, dict | list):
            if level >= depth and level > 0:
                return True
            fields = z.items() if isinstance(z, dict) else ((key, v) for v in z)
            return all(ok(v, k, level + 1) for k, v in fields)
        number = (isinstance(z, int | float) and not isinstance(z, bool)) or (
            isinstance(z, str) and bool(_NUMBER_TEXT_RX.match(z))
        )
        if not number:
            return True
        # "totalAPIDuration" as "total_api_duration"
        key = re.sub(r"([A-Z])([A-Z][a-z])", r"\1_\2", key)
        key = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", key)
        return bool(_BOOKKEEPING_RX.search(key.lower()))

    if math.isfinite(depth):
        return all(ok(r, "", 0) for r in x)
    return ok(x, "", 0)


def _sample_similar_on() -> bool:
    """Port of ``R/similar-files.R::.sample_similar_on()``: whether files are opened by a sample.

    ``True`` by default; set ``options({"metacheck.sample_similar": False})`` to
    open every file.
    """
    from metacheck.utils import get_option

    return get_option("metacheck.sample_similar", True) is True


def _similar_sample(
    idx: Sequence[int],
    paths: Sequence[Any],
    k: int = 3,
    max_dirs: int = 10,
) -> list[int]:
    """Port of ``R/similar-files.R::.similar_sample()``: rows of a group to open.

    The first, middle and last by path (*k* of them, spread evenly using R's
    1-based rounding), so a sample is the same on every run. A group that spans
    several folders also opens the first file of each of up to *max_dirs* of
    its folders, spread evenly.
    """
    idx_list = list(idx)
    paths_list = list(paths)
    if not idx_list:
        return []
    ord_pos = sorted(range(len(idx_list)), key=lambda j: r_sort_key(paths_list[j]))
    o = [idx_list[j] for j in ord_pos]
    smp = [o[p] for p in _spread_positions(len(o), k)]
    dirs = [_r_dirname(paths_list[j]) for j in ord_pos]
    ud = list(dict.fromkeys(dirs))
    if len(ud) > 1:
        pick = [ud[p] for p in _spread_positions(len(ud), max_dirs)]
        first_dir: dict[str, int] = {}
        for pos, d in enumerate(dirs):
            first_dir.setdefault(d, pos)
        smp.extend(o[first_dir[d]] for d in pick)
    return list(dict.fromkeys(smp))


def _coalesce_paths(files: pd.DataFrame) -> list[str | None]:
    n = len(files)
    fp = files["file_path"].tolist() if "file_path" in files.columns else [None] * n
    fn = files["file_name"].tolist() if "file_name" in files.columns else [None] * n
    return [
        (None if is_missing(b) else str(b)) if is_missing(a) else str(a)
        for a, b in zip(fp, fn, strict=True)
    ]


def _similar_plan(
    files: pd.DataFrame,
    rows: Sequence[int],
    read_sigs: Callable[[list[int]], Sequence[str | None]],
    min_n: int = 10,
    k: int = 3,
) -> list[int | None]:
    """Port of ``R/similar-files.R::.similar_plan()``: sampling plan for zips and data files.

    ``read_sigs(idx)`` opens the files of 0-based rows *idx* and returns each
    file's signature string (``None`` for a file that could not be opened or
    must not be taken from a sample); a row is opened at most once. Returns,
    for each row of *files*, the 0-based row of the sampled file it is taken to
    be like (``None`` for a file that is opened, or in no group).
    """
    n = len(files)
    out: list[int | None] = [None] * n
    sigs: list[str | None] = [None] * n
    opened: list[bool] = [False] * n
    paths = _coalesce_paths(files)

    def sig_of(idx: list[int]) -> list[str | None]:
        new = [i for i in idx if not opened[i]]
        if new:
            try:
                res = list(read_sigs(new))
            except Exception:
                res = [None] * len(new)
            for i, val in zip(new, res, strict=False):
                sigs[i] = None if is_missing(val) else str(val)
            for i in new:
                opened[i] = True
        return [sigs[i] for i in idx]

    def try_groups(cur_rows: Sequence[int], folder: str) -> None:
        grp = _similar_groups(files, cur_rows, min_n=min_n, folder=folder)
        for g in dict.fromkeys(v for v in grp if v is not None):
            idx = [i for i, v in enumerate(grp) if v == g]
            smp = _similar_sample(idx, [paths[i] for i in idx], k=k)
            s = sig_of(smp)
            if s and all(v is not None for v in s) and len(set(s)) == 1:
                smp_set = set(smp)
                for i in idx:
                    if i not in smp_set:
                        out[i] = smp[0]
            elif folder == "top":
                try_groups(idx, "dir")

    try_groups(list(rows), "top")
    return out


def _zip_sample_similar(
    files: pd.DataFrame,
    rows: Sequence[int],
    src: Sequence[Any],
    peek: Callable[[int], pd.DataFrame | None],
    min_n: int = 10,
    k: int = 3,
) -> list[str | None]:
    """Port of ``R/similar-files.R::.zip_sample_similar()``: which zips need not be opened.

    ``peek(i)`` opens the zip of 0-based row *i* and returns ``zip_peek()``'s
    listing or ``None``. *src* is each row's address as ``zip_peek()`` gets it.
    Returns one entry per row of *files*: for a zip that is not opened, the
    address of the first sampled zip of its group (``similar_to``); ``None``
    otherwise.
    """
    from metacheck.archives.zip_peek import _is_zip
    from metacheck.codecheck.core import code_lang
    from metacheck.datacheck.files import data_classify_files

    def sig_one(i: int) -> str | None:
        try:
            p = peek(i)
        except Exception:
            return None
        if p is None or len(p) == 0 or "name" not in p.columns:
            return None
        nm = [_basename(x) for x in p["name"].tolist()]
        langs = code_lang(nm)
        lang_list = langs if isinstance(langs, list) else [langs]
        if any(lg is not None for lg in lang_list) or any(_is_zip(nm)):
            return None
        types = list(dict.fromkeys(data_classify_files(nm)))
        if len(types) != 1:
            return None
        exts = sorted({file_ext1(x).lower() for x in nm}, key=r_sort_key)
        return f"{len(nm)}|{types[0]}|{','.join(exts)}"

    def read_sigs(idx: list[int]) -> list[str | None]:
        return [sig_one(i) for i in idx]

    like = _similar_plan(files, rows, read_sigs, min_n=min_n, k=k)
    src_list = list(src)
    return [
        None if lk is None else (None if is_missing(src_list[lk]) else str(src_list[lk]))
        for lk in like
    ]


def _data_file_signature(path: Any) -> str | None:
    """Port of ``R/similar-files.R::.data_file_signature()``: tabular signature of a data file.

    Whether it is JSON written as text, whether it is a trial-level export,
    its sheets, and the names of its columns in order. ``None`` for a file that
    cannot be read as a table.
    """
    import pandas as pd

    from metacheck.datacheck._checks_format import _bh_is_trial_level_file, _text_holds_json
    from metacheck.datacheck.files import _data_file_sheets, data_read_head

    if path is None or is_missing(path):
        return None
    p = os.fspath(path)
    if not p or not os.path.exists(p):
        return None
    try:
        res = _text_holds_json([p])
        is_json = bool(res[0]) if res else False
    except Exception:
        is_json = False
    try:
        is_trial = _bh_is_trial_level_file(p) is True
    except Exception:
        is_trial = False
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            df = data_read_head(p, n_rows=5)
    except Exception:
        df = None
    if not isinstance(df, pd.DataFrame) or df.shape[1] == 0:
        return None
    try:
        sheets = _data_file_sheets(p)
    except Exception:
        sheets = None
    sheet_txt = "\t".join(str(s) for s in (sheets or ()))
    col_txt = "\t".join(str(c) for c in df.columns)
    return "\n".join(
        [
            "TRUE" if is_json else "FALSE",
            "TRUE" if is_trial else "FALSE",
            sheet_txt,
            col_txt,
        ]
    )


def _archive_data_signature(
    path: Any,
    row: pd.DataFrame,
    skip_types: Any = "materials",
    max_bytes: float = math.inf,
    max_total: float = math.inf,
) -> str | None:
    """Port of ``R/similar-files.R::.archive_data_signature()``: signature of a downloaded archive.

    Unpacks *path* (a zip or single compressed file) with ``_expand_zip`` or
    ``_expand_compressed``. A file ``data_check`` reads as a table counts by
    its columns (:func:`_data_file_signature`), any other file by its extension
    and type; these are joined in sorted order. ``None`` when the archive could
    not be unpacked, hit a limit, or holds an unreadable table.
    """
    import pandas as pd

    from metacheck.archives.zip_peek import (
        _expand_compressed,
        _expand_zip,
        _is_single_compress,
        _is_zip,
    )
    from metacheck.utils import local_options

    if path is None or is_missing(path):
        return None
    p = os.fspath(path)
    if not p or not os.path.exists(p):
        return None
    expand: Callable[..., pd.DataFrame]
    if _is_zip(p)[0]:
        expand = _expand_zip
    elif _is_single_compress(p)[0]:
        expand = _expand_compressed
    else:
        return None
    try:
        with local_options({"metacheck.verbose": False}):
            rows = expand(p, row, skip_types=skip_types, max_bytes=max_bytes, max_total=max_total)
    except Exception:
        return None
    if not isinstance(rows, pd.DataFrame) or len(rows) == 0:
        return None
    for attr in ("oversize", "over_budget", "unpack_failed"):
        val = rows.attrs.get(attr)
        if val is not None and len(val) > 0:
            return None

    n = len(rows)
    dtypes = rows["data_type"].tolist() if "data_type" in rows.columns else [None] * n
    dformats = rows["data_format"].tolist() if "data_format" in rows.columns else [None] * n
    fnames = rows["file_name"].tolist() if "file_name" in rows.columns else [None] * n
    flocs = rows["file_location"].tolist() if "file_location" in rows.columns else [None] * n

    sigs: list[str] = []
    for dt, dfmt, fn, loc in zip(dtypes, dformats, fnames, flocs, strict=True):
        is_tab = (not is_missing(dt) and dt == "data") and (
            (not is_missing(dfmt) and dfmt == "tabular")
            or (not is_missing(fn) and _TAB_TXT_RE.search(str(fn)) is not None)
        )
        if is_tab:
            s = _data_file_signature(loc)
            if s is None:
                return None
            sigs.append(s)
        else:
            ext = file_ext1(None if is_missing(fn) else str(fn)).lower()
            dt_str = "NA" if is_missing(dt) else str(dt)
            sigs.append(f"{ext}|{dt_str}")
    sigs.sort(key=r_sort_key)
    return "\n\n".join(sigs)


def _data_sample_similar(
    files: pd.DataFrame,
    rows: Sequence[int],
    fetch: Callable[[list[int]], Sequence[str | None]],
    min_n: int = 10,
    k: int = 3,
) -> dict[str, list[str | None]]:
    """Port of ``R/similar-files.R::.data_sample_similar()``: which data files need not be read.

    ``fetch(idx)`` downloads the 0-based rows *idx* and returns their
    ``file_location`` (``None`` where the download failed). Returns
    ``{"similar_to": [...], "location": [...]}`` with one entry per row of
    *files*.
    """
    n = len(files)
    location: list[str | None] = [None] * n

    def read_sigs(idx: list[int]) -> list[str | None]:
        try:
            loc = list(fetch(idx))
        except Exception:
            loc = [None] * len(idx)
        for i, val in zip(idx, loc, strict=False):
            location[i] = None if is_missing(val) else str(val)
        return [_data_file_signature(None if is_missing(val) else str(val)) for val in loc]

    like = _similar_plan(files, rows, read_sigs, min_n=min_n, k=k)
    paths = _coalesce_paths(files)
    urls = files["file_url"].tolist() if "file_url" in files.columns else [None] * n
    addr = [p if is_missing(u) else str(u) for u, p in zip(urls, paths, strict=True)]
    similar_to = [None if lk is None else addr[lk] for lk in like]
    return {"similar_to": similar_to, "location": location}


def _data_similar_on_disk(
    files: pd.DataFrame,
    rows: Sequence[int],
    min_n: int = 10,
    k: int = 3,
    size_factor: float = 3,
    all_of: int = 0,
    all_bytes: float = 0,
) -> list[str | None]:
    """Port of ``R/similar-files.R::.data_similar_on_disk()``: which files on disk need not be read
    in full and described.

    *rows* are 0-based rows of data files that are on disk (a folder of the user's own, the files
    unpacked from a downloaded zip). Opening them costs no request, so the first rows of every file
    are read (:func:`_data_file_signature`), and files are alike when they are in the same
    repository of the same paper, have the same extension, the same columns, sheets and format, and
    a size within a factor *size_factor* of the median of such files, wherever in the deposit they
    lie. Of *min_n* or more files that are alike, *k* are read (the first, middle and last by path).
    ``data_check`` reads every file of a group of at most *all_of* files that have at most
    *all_bytes* bytes together: that takes seconds, and an e-mail address or an impossible age in a
    file that is not read is missed (metacheck reads 3 of 10 small files).

    Returns one entry per row of *files*: for a file that is not read, the address of the first file
    of its group that is (``file_url``, or ``file_path``), ``None`` otherwise.
    """
    n = len(files)
    similar_to: list[str | None] = [None] * n
    if len(rows) < min_n:
        return similar_to

    def column(name: str) -> list[Any]:
        return files[name].tolist() if name in files.columns else [None] * n

    # (only files of which there are `min_n` with one extension are opened: an .rds or .RData file
    # is read whole for its first rows)
    location, repo, paper = map(column, ("file_location", "repo_url", "paper_id"))
    kinds: dict[tuple[str, ...], list[int]] = {}
    for i in rows:
        of = ("" if is_missing(v) else str(v) for v in (repo[i], paper[i]))
        kinds.setdefault((*of, file_ext1(str(location[i])).lower()), []).append(i)
    alike: dict[tuple[tuple[str, ...], str], list[int]] = {}
    for kind, members in kinds.items():
        if len(members) < min_n:
            continue
        for i in members:
            signature = _data_file_signature(location[i])
            if signature is not None:
                alike.setdefault((kind, signature), []).append(i)

    paths = _coalesce_paths(files)
    for group in alike.values():
        if len(group) < min_n:
            continue
        sizes = [os.path.getsize(location[i]) for i in group]
        middle = statistics.median(sizes)
        kept = [
            (i, s)
            for i, s in zip(group, sizes, strict=True)
            if middle / size_factor <= s <= middle * size_factor
        ]
        if len(kept) < min_n or (len(kept) <= all_of and sum(s for _, s in kept) <= all_bytes):
            continue
        group = sorted((i for i, _ in kept), key=lambda i: r_sort_key(paths[i]))
        read = [group[at] for at in _spread_positions(len(group), k)]
        url = files["file_url"].iloc[read[0]] if "file_url" in files.columns else None
        like = paths[read[0]] if is_missing(url) else str(url)
        for i in set(group).difference(read):
            similar_to[i] = like
    return similar_to
