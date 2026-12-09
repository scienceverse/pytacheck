"""File-naming convention checks (port of ``R/file-naming.R``).

Checks file names against the metacheck "machine readable FAIR data and code"
guide: no spaces or special characters, no diacritics, zero-padded numbering across
sibling files, and path-length budgets. Used by ``repo_check`` to surface naming problems.

A file of a type metacheck does not know is not a naming problem (#648): the "unclassifiable"
rule made every such file a "bad" naming problem (10,587 files in 150 of 563 papers: model
files, game-engine assets, genomics and brain-scan formats, Stata help files), which the
authors could not fix by renaming. ``repo_check`` lists those files on their own.

There is no date rule: metacheck's flagged every run of 8 digits that is not a
valid ``YYYYMMDD`` date, but nothing in a file name says whether 8 digits were
meant as a date or are an accession number, a DOI suffix or a participant code,
so it only gave false positives (metacheck 8c1f6c1, #462; D91).

Like metacheck, this deliberately does not check letter case or
underscore-vs-dash separator consistency: metacheck's own classifiers match
keywords anywhere in a name with any separator, so nothing depends on them. Two paths that differ
ONLY in case are a different matter (``case-clash``, #700).
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

import pandas as pd

from metacheck._r import grepl, regexec, slashed
from metacheck._values import is_missing

__all__ = ["check_file_naming"]

#: R: .file_naming_severity -- "bad" rules break something real; "suggestion"
#: rules are conventions metacheck does not depend on (never affect the light).
FILE_NAMING_SEVERITY: dict[str, str] = {
    "spaces": "bad",
    "special-characters": "bad",
    "diacritics": "bad",
    "zero-padding": "suggestion",
    "path-length-255": "bad",
    "path-length-228": "suggestion",
    "directory-length-100": "suggestion",
    "filename-length-50": "suggestion",
    "case-clash": "bad",
}

_SPECIAL_RX = "[^A-Za-z0-9._ -]"
_NON_ASCII_RX = "[^\x01-\x7f]"  # R: "[^\x01-\x7F]" (real control characters)
_PADDING_RX = "^(.*?)([0-9]+)([^0-9]*)$"

_DETAIL = {
    "spaces": "contains a space",
    "special-characters": ("contains a character other than letters, digits, underscore, or dash"),
    "diacritics": "contains non-ASCII characters (e.g. accented letters)",
}

_COLUMNS = ["file_name", "rule", "severity", "detail"]

Row = tuple[str | None, str, str]  # (file_name, rule, detail)


# -- R helpers -----------------------------------------------------------------


def _chr_list(x: Any) -> list[str | None]:
    """An R character-vector argument as a list of optional strings."""
    if x is None:
        return []
    if isinstance(x, str):
        return [x]
    if isinstance(x, pd.Series | pd.Index):
        x = x.tolist()
    if isinstance(x, Iterable) and not isinstance(x, Mapping):
        return [None if is_missing(v) else str(v) for v in x]
    return [None if is_missing(x) else str(x)]


def _expand(path: str) -> str:
    """R's tilde expansion (``path.expand()``), which basename()/dirname() apply."""
    return os.path.expanduser(path) if path.startswith("~") else path


def _r_basename(path: str | None) -> str | None:
    """R ``basename()`` on Unix (trailing slashes dropped; ``NA`` stays ``NA``)."""
    if path is None:
        return None
    return slashed(_expand(path)).rstrip("/").rpartition("/")[2]


def _r_dirname(path: str | None) -> str | None:
    """R ``dirname()`` on Unix (``"."`` for a bare name; ``NA`` stays ``NA``)."""
    if path is None:
        return None
    path = _expand(path)
    if path == "":
        return ""
    stripped = path.rstrip("/")
    if not stripped:
        return "/"
    head, sep, _ = stripped.rpartition("/")
    if not sep:
        return "."
    head = head.rstrip("/")
    return head if head else "/"


def _frame(rows: Sequence[tuple[Any, ...]], columns: Sequence[str]) -> pd.DataFrame:
    # Python-backed strings: a name that is not valid UTF-8 keeps its surrogates,
    # which Arrow's (pandas' default with pyarrow installed) cannot hold
    raw = pd.StringDtype("python")
    return pd.DataFrame(
        {col: pd.Series([r[i] for r in rows], dtype=raw) for i, col in enumerate(columns)}
    )


# -- per-file rules ------------------------------------------------------------


def _check_rows(file_names: list[str | None]) -> list[Row]:
    """The rules that apply to each file on its own, for every file at once, rows in file order.

    A name with bytes that are not valid UTF-8 is checked like any other (its
    undecodable bytes count as special, non-ASCII characters); metacheck's
    ``sub()`` refuses it and the whole check fails (U76).
    """
    bases = [_r_basename(f) for f in file_names]
    special = grepl(_SPECIAL_RX, bases)
    non_ascii = grepl(_NON_ASCII_RX, bases)
    rows: list[Row] = []
    for i, base in enumerate(bases):
        f = file_names[i]
        if base is not None and " " in base:
            rows.append((f, "spaces", _DETAIL["spaces"]))
        if special[i]:
            rows.append((f, "special-characters", _DETAIL["special-characters"]))
        if non_ascii[i]:
            rows.append((f, "diacritics", _DETAIL["diacritics"]))
    return rows


def _file_naming_check_names(file_name: Any) -> pd.DataFrame:
    """Port of ``R/file-naming.R::.file_naming_check_names()`` (metacheck 0.5.2).

    Checks every file name (its basename) against the rules that apply to a file in
    isolation -- spaces, special characters and diacritics -- at once. Returns one row per
    file and rule broken, the files in the order given and each file's rules in rule order:
    ``file_name``, ``rule``, ``detail`` (0 rows when every name is clean).
    """
    return _frame(_check_rows(_chr_list(file_name)), ["file_name", "rule", "detail"])


# -- zero padding --------------------------------------------------------------


def _padding_rows(file_names: list[str | None], folder: list[str] | None = None) -> list[Row]:
    bases = [_r_basename(f) for f in file_names]
    parts = regexec(_PADDING_RX, bases)
    if folder is None:
        folder = [""] * len(file_names)
    # families: the folder, and the prefix and suffix around the LAST run of digits, in
    # first-seen order. Only files of one folder of one repository are compared
    # ("fig1.png" in one repository was marked because another repository held "fig10.png").
    families: dict[str, list[tuple[int, int]]] = {}
    for i, p in enumerate(parts):
        if p and len(p) == 4:
            families.setdefault(f"{folder[i]}\r{p[1]}\r{p[3]}", []).append((i, len(p[2])))
    rows: list[Row] = []
    for members in families.values():
        if len(members) < 2:
            continue  # nothing to be inconsistent with
        target = max(w for _, w in members)
        detail = (
            "numbered inconsistently with sibling files (pad to "
            f"{target:d} digit{'' if target == 1 else 's'} so names sort in numeric order)"
        )
        rows.extend((file_names[i], "zero-padding", detail) for i, w in members if w < target)
    return rows


def _file_naming_check_padding(file_names: Any, folder: Any = None) -> pd.DataFrame:
    """Port of ``R/file-naming.R::.file_naming_check_padding()``.

    *folder* is the repository and folder each file is in: only files of one folder are
    compared; ``None`` compares all files, as in one folder.

    Within a family of files sharing the text around their last run of digits
    (``data-2.csv``, ``data-11.csv`` -> ``data-<N>.csv``), numbers narrower
    than the family's widest are reported (``rule = "zero-padding"``) so that
    lexicographic sort matches numeric sort. Families of one are never
    reported. Returns ``file_name``, ``rule``, ``detail``.
    """
    fold = None if folder is None else [str(f) for f in _chr_list(folder)]
    return _frame(_padding_rows(_chr_list(file_names), fold), ["file_name", "rule", "detail"])


# -- path lengths --------------------------------------------------------------


_LENGTH_DETAIL = {
    "path-length-255": "The path is {} characters, over the 255-character limit",
    "path-length-228": (
        "The path is {} characters, over the recommended 228, which leaves room for a download folder"
    ),
    "directory-length-100": "The folder path is {} characters, over the recommended 100",
    "filename-length-50": "The file name is {} characters, over the recommended 50",
}


def _length_rows(file_path: list[str | None]) -> list[Row]:
    paths = [None if p is None else p.replace("\\", "/") for p in file_path]
    dir_part = [_r_dirname(p) for p in paths]
    dir_part = ["" if d == "." else d for d in dir_part]
    base_part = [_r_basename(p) for p in paths]

    def nchar(x: list[str | None]) -> list[int | None]:
        return [None if s is None else len(s) for s in x]

    rows: list[Row] = []

    def add_rows(actual: list[int | None], rule: str, budget: int) -> None:
        hit = [None if a is None else a > budget for a in actual]
        if not any(h is True for h in hit):
            if any(h is None for h in hit):
                # R: `if (!any(hit))` with NA
                raise ValueError("missing value where TRUE/FALSE needed")
            return
        for p, h, a in zip(paths, hit, actual, strict=True):
            if h is None:  # x[NA] is NA
                rows.append((None, rule, _LENGTH_DETAIL[rule].format("NA")))
            elif h:
                rows.append((p, rule, _LENGTH_DETAIL[rule].format(a)))

    n_path = nchar(paths)
    add_rows(n_path, "path-length-255", 255)
    add_rows(n_path, "path-length-228", 228)
    add_rows(nchar(dir_part), "directory-length-100", 100)
    add_rows(nchar(base_part), "filename-length-50", 50)
    return rows


def _file_naming_check_length(file_path: Any) -> pd.DataFrame:
    """Port of ``R/file-naming.R::.file_naming_check_length()``.

    Path-length budgets of the FAIR guide: 255 characters for the whole
    relative path (``path-length-255``), 228 allowing for a typical Downloads
    prefix (``path-length-228``), 100 for the directory part
    (``directory-length-100``) and 50 for the file name
    (``filename-length-50``). Backslashes count as separators. Returns
    ``file_name`` (the path), ``rule``, ``detail``, grouped by rule. As in R, a
    missing path raises ``ValueError`` unless another path breaks every budget
    (``check_file_naming`` leaves missing paths out first).
    """
    return _frame(_length_rows(_chr_list(file_path)), ["file_name", "rule", "detail"])


def _file_naming_check_case(file_path: Any, repo: Any = None) -> pd.DataFrame:
    """Port of ``R/file-naming.R::.file_naming_check_case()``.

    Paths of one repository that differ only in capital letters ("data.csv", "Data.csv"): on
    Windows and macOS they cannot be stored side by side, so unpacked or downloaded there one
    replaces the other (#700). *repo* groups the paths by repository (``None``: all one
    repository). Returns ``file_name``, ``rule``, ``detail``, one row per such path.
    """
    from metacheck._r import r_sorted
    from metacheck.datacheck.files import _tolower

    paths = _chr_list(file_path)
    if repo is None:
        repos: list[str | None] = [""] * len(paths)
    else:
        rv = _chr_list(repo)
        repos = [rv[i % len(rv)] for i in range(len(paths))] if rv else [""] * len(paths)
    by_repo: dict[str | None, list[str]] = {}
    for fp, r in zip(paths, repos, strict=True):
        if fp is not None:
            by_repo.setdefault(r, []).append(fp)
    # split() by the repository's factor: its levels in sorted order, a missing one last
    levels = r_sorted([r for r in by_repo if r is not None])
    order = [*levels, *([None] if None in by_repo else [])]
    rows: list[Row] = []
    for r in order:
        uniq = list(dict.fromkeys(by_repo[r]))
        low = [_tolower(x) for x in uniq]
        seen: set[str] = set()
        dup: set[str] = set()
        for lo in low:
            (dup if lo in seen else seen).add(lo)
        clash = [lo in dup for lo in low]
        pc = [x for x, c in zip(uniq, clash, strict=True) if c]
        lc = [x for x, c in zip(low, clash, strict=True) if c]
        for x, lo in zip(pc, lc, strict=True):
            others = ", ".join(y for y, ly in zip(pc, lc, strict=True) if ly == lo and y != x)
            rows.append(
                (
                    x,
                    "case-clash",
                    f"The path differs only in capital letters from {others}: on Windows and "
                    "macOS the two cannot be stored side by side, so one replaces the other",
                )
            )
    return _frame(rows, ["file_name", "rule", "detail"])


# -- check_file_naming() -------------------------------------------------------


def _rep_len(x: Any, n: int) -> list[str | None]:
    values = _chr_list(x) if x is not None else [None]
    if not values:
        values = [None]
    return [values[i % len(values)] for i in range(n)]


def _paste_na(x: Any) -> str:
    """``as.character()`` then ``paste()`` of one value: ``NA`` is ``"NA"``."""
    return "NA" if x is None or (isinstance(x, float) and x != x) else str(x)


def check_file_naming(
    file_name: Any, file_path: Any = None, data_type: Any = None, repo: Any = None
) -> pd.DataFrame:
    """Check repository files against the FAIR file-naming conventions.

    Port of ``R/file-naming.R::check_file_naming()``.

    Parameters
    ----------
    file_name:
        file basenames (a string or a sequence of strings).
    file_path:
        repo-relative paths, used only for the path-length budgets; ``None``
        (the default) means R's default ``file_path = file_name``.
    data_type:
        an optional ``data_check`` semantic type per file (recycled; see
        ``data_classify_files()``); not used any more: it was only used for a rule that made a file
        of an unknown type a naming problem, which was removed (#648).
        ``None`` is R's ``NA_character_``.
    repo:
        optional repository of each file: paths that differ only in capital letters are looked
        for within each repository (default: all files are one repository).

    Returns
    -------
    A data frame with one row per violation: ``file_name``, ``rule``,
    ``severity`` (``"bad"`` or ``"suggestion"``) and ``detail``; the per-file
    rules come first (in file order), then zero padding, then path lengths.
    0 rows when every file is clean.

    Notes
    -----
    ``"bad"`` rules: spaces, special characters, diacritics, the hard 255-character path
    limit, and a path that differs only in capital letters from another in the same repository
    (``case-clash``). ``"suggestion"``
    rules: unpadded sibling numbering and the 228/100/50-character budgets. A file
    without a name or a path has nothing to check and is left out.
    """
    names = _chr_list(file_name)
    n = len(names)
    if n == 0:
        return _frame([], _COLUMNS)
    paths = names if file_path is None else _chr_list(file_path)
    # R still recycles it (rep_len()), though no rule reads it any more
    _rep_len(data_type, n)

    # a file without a name (a platform listing can have one) has nothing to check
    keep = [i for i, nm in enumerate(names) if nm is not None]
    rows = _check_rows([names[i] for i in keep])
    # sibling files are the files of one folder of one repository
    repos = [""] * n if repo is None else [_paste_na(r) for r in _rep_len(repo, n)]
    path_all = _rep_len(paths, n)
    folder = [
        f"{r}\r{'NA' if p is None else _r_dirname(p.replace(chr(92), '/'))}"
        for r, p in zip(repos, path_all, strict=True)
    ]
    rows += _padding_rows(
        [nm for nm in names if nm is not None],
        [f for f, nm in zip(folder, names, strict=True) if nm is not None],
    )
    rows += _length_rows([p for p in paths if p is not None])
    rows += [
        (f, rule, detail)
        for f, rule, detail in _file_naming_check_case(paths, repo).itertuples(index=False)
    ]
    return _frame(
        [(f, rule, FILE_NAMING_SEVERITY.get(rule), detail) for f, rule, detail in rows],
        _COLUMNS,
    )
