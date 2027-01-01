"""Evidence from authors' scripts and stored score columns (port of ``R/scale-evidence.R``).

Used by ``codebook_check`` (``.scale_groups_add_evidence()``) to extract column
sets scored or tested for reliability in R, Python, SPSS, Stata and Jupyter
notebook scripts, plus stored score columns (``score_of`` from ``data_check``).
"""

from __future__ import annotations

import functools
import hashlib
import os
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck._json import loads as json_loads
from metacheck._r.base import trimws
from metacheck._r.regex import (
    compile_r,
    grepl,
    gsub,
    regexec,
    regextract,
    regextract_all,
    strsplit,
    sub,
)
from metacheck._values import as_int, as_str, field, is_missing

if TYPE_CHECKING:
    import pandas as pd

__all__ = [
    "_code_file_statements",
    "_code_measurement_models",
    "_code_name_vector",
    "_code_score_only_counts",
    "_code_score_statements",
    "_code_statement_columns",
    "_code_statements_of",
    "_code_target",
    "_code_words",
    "_code_written_sums",
    "_same_file_before",
    "_scale_groups_add_evidence",
    "_scale_structure",
    "_score_of_columns",
]

# Words of a statement that averages or sums columns into a score.
_CODE_SCORE_RE = (
    r"(rowMeans|rowSums|row_means|row_sums|rowmean|rowtotal|rowmeans|"
    r"\bmean\s*\(|\bsum\s*\(|\bMEAN(\.[0-9]+)?\s*\(|\bSUM(\.[0-9]+)?\s*\(|"
    r"\.(mean|sum)\s*\(\s*axis\s*=\s*1|\bapply\s*\([^,]*,\s*1\s*,\s*(mean|sum)\b)"
)
# Words of a statement that tests the reliability of columns.
_CODE_RELIABILITY_RE = (
    r"(\balpha\s*\(|\bomega\s*\(|\bRELIABILITY\b|scoreItems|scoreFast|"
    r"cronbach|\breliability\s*\(|splitHalf|\bci\.reliability)"
)
# Words of a statement that summarises rows (averages trials, people or groups, not items).
_CODE_ROW_SUMMARY_RE = (
    r"(summari[sz]e\s*\(|\baggregate\s*\(|\btapply\s*\(|\bddply\s*\(|"
    r"group_by\s*\(|\bAGGREGATE\b|\.groupby\s*\(|\.agg\s*\()"
)
_CODE_ROWWISE_RE = r"(rowwise|c_across|rowMeans|rowSums|row_means|row_sums|axis\s*=\s*1)"
_CODE_NON_R_PY_SCORE_RE = (
    r"\b(MEAN|SUM)(\.[0-9]+)?\s*\(|\brow(mean|total)\b|\bapply\s*\([^,]*,\s*1\s*,"
)
_CODE_MEAN_SUM_CALL_RE = r"(?<![A-Za-z0-9_.])(mean|sum)\s*\("
_CODE_COMPARE_RE = r"==|!=|<=|>=|%in%|<|>"
_CODE_COUNT_FN_RE = r"\b(is\.na|grepl|names)\s*\("
_CODE_PIPE_ASSIGN_RE = r"%>%|\|>|<-|->|<<-"

_TARGET_RE = (
    r"""([A-Za-z_][A-Za-z0-9_.]*)["'\]]*\s*(<-|=)\s*([A-Za-z_.]+::)?"""
    r"(rowMeans|rowSums|row_means|row_sums|rowmean|rowtotal|mean|sum|MEAN|SUM)\b"
)
_LHS_ASSIGN_RE = r"^[^(=<]*?(<-|(?<![=!<>])=(?!=))"
_TARGET_STOP = frozenset(
    {"COMPUTE", "compute", "egen", "gen", "generate", "replace", "df", "data", "dat", "d"}
)

_ID_RE = r"[A-Za-z_.][A-Za-z0-9_.]*"
_NAME_VEC_EL = r"""("[^"]*"|'[^']*'|[A-Za-z_.][A-Za-z0-9_.]*)"""
_NAME_VEC_RE = rf"^(c|list)?\s*[([]\s*{_NAME_VEC_EL}(\s*,\s*{_NAME_VEC_EL})*\s*,?\s*[])]$"

_WRITTEN_SUM_RE = (
    rf"""(?<![A-Za-z0-9_.])({_ID_RE})["'`]*\s*(?:<-|(?<![=!<>~])=(?![=~]))"""
    rf"""\s*[(\s]*({_ID_RE}(?:\s*\+\s*{_ID_RE})+)[)\s]*(?:/\s*[0-9.]+)?"""
    r"(?=\s*(?:[,);]|\.?\s*$|\bif\b))"
)

_MEASUREMENT_ITEM_RE = rf"(?:[A-Za-z0-9_.]+\s*\*\s*)?{_ID_RE}"
_MEASUREMENT_RE = (
    rf"(?<![A-Za-z0-9_.])({_ID_RE})\s*=~\s*({_MEASUREMENT_ITEM_RE}"
    rf"(?:\s*\+\s*{_MEASUREMENT_ITEM_RE})*)"
)

_RNG_DO_RE = r"([A-Za-z_][A-Za-z0-9_.]*)\s*(-|TO|to)\s*([A-Za-z_][A-Za-z0-9_.]*)"
_RNG_DEFAULT_RE = r"([A-Za-z_][A-Za-z0-9_.]*)\s*(\bTO\b|\bto\b|:)\s*([A-Za-z_][A-Za-z0-9_.]*)"
_STEM_RE = (
    r"""(starts_with|matches|grepl?|regex\s*=|like\s*=)\s*\(?\s*["']\^?[A-Za-z_.][A-Za-z0-9_.]*"""
)
_CONTAINS_RE = r"""contains\s*\(\s*["'][^"']+"""
_SEQ_RE = (
    r"""(paste0\s*\(\s*["'][^"']*["']\s*,\s*[0-9]+\s*:\s*[0-9]+(\s*,\s*["'][^"']*["'])?|"""
    r"""paste\s*\(\s*["'][^"']*["']\s*,\s*[0-9]+\s*:\s*[0-9]+\s*,\s*sep\s*=\s*["']{2}|"""
    r"""sprintf\s*\(\s*["'][^"']*%0?[0-9]*d[^"']*["']\s*,\s*[0-9]+\s*:\s*[0-9]+)"""
)


def _unique_preserve(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _code_score_only_counts(s: str) -> bool:
    """Whether a statement's ``mean()`` / ``sum()`` calls only count or compare.

    Port of ``R/scale-evidence.R::.code_score_only_counts()``.
    """
    if grepl(_CODE_ROWWISE_RE, s, perl=True) or grepl(_CODE_NON_R_PY_SCORE_RE, s, perl=True):
        return False
    matches = list(compile_r(_CODE_MEAN_SUM_CALL_RE, perl=True).finditer(s))
    if not matches:
        return False
    pipe_assign_re = compile_r(_CODE_PIPE_ASSIGN_RE)
    cmp_re = compile_r(_CODE_COMPARE_RE)
    cnt_re = compile_r(_CODE_COUNT_FN_RE, perl=True)
    n = len(s)
    for m in matches:
        from_idx = m.end()
        i = from_idx
        depth = 1
        while i < n and depth > 0:
            ch = s[i]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            i += 1
        arg = s[from_idx : max(from_idx, i - 1)] if depth == 0 else s[from_idx:]
        bare = pipe_assign_re.sub(" ", arg)
        if cmp_re.search(bare) is None and cnt_re.search(arg) is None:
            return False
    return True


def _scale_structure(
    structure_df: pd.DataFrame | None,
    code_tbl: pd.DataFrame | None = None,
    deposit_files: str | Iterable[Any] | None = None,
) -> pd.DataFrame | None:
    """The deposit's files as the scale steps need them.

    Port of ``R/scale-evidence.R::.scale_structure()``: fills missing
    ``file_location`` on code rows from ``code_check``'s table when those
    files exist on disk, and appends name-only rows for additional
    *deposit_files* not already in ``file_name``.
    """
    import pandas as pd

    if not isinstance(structure_df, pd.DataFrame):
        return structure_df
    s = structure_df.copy()

    def _key_list(df: pd.DataFrame) -> list[str]:
        repos = df["repo_url"].tolist()
        paths = df["file_path"].tolist()
        out: list[str] = []
        for r, fp in zip(repos, paths, strict=True):
            rs = "NA" if is_missing(r) else str(r)
            fps = "NA" if is_missing(fp) else str(fp)
            norm = sub("^/+", "", gsub(r"[\\]", "/", fps))
            out.append(f"{rs}\r{norm}")
        return out

    if (
        len(s) > 0
        and isinstance(code_tbl, pd.DataFrame)
        and len(code_tbl) > 0
        and all(c in s.columns for c in ("repo_url", "file_path", "file_location", "data_type"))
        and all(c in code_tbl.columns for c in ("repo_url", "file_path", "file_location"))
    ):
        code_keys = _key_list(code_tbl)
        code_locs = [as_str(v) for v in code_tbl["file_location"].tolist()]
        first_loc: dict[str, str | None] = {}
        for k, loc in zip(code_keys, code_locs, strict=True):
            first_loc.setdefault(k, loc)
        s_keys = _key_list(s)
        s_dtype = [as_str(v) for v in s["data_type"].tolist()]
        s_loc = [as_str(v) for v in s["file_location"].tolist()]
        new_loc = list(s["file_location"].tolist())
        changed = False
        for i, k in enumerate(s_keys):
            if s_dtype[i] == "code" and (s_loc[i] is None or s_loc[i] == ""):
                cand = first_loc.get(k)
                if cand is not None and cand != "" and os.path.exists(cand):
                    new_loc[i] = cand
                    changed = True
        if changed:
            s["file_location"] = pd.Series(new_loc, dtype="string", index=s.index)

    if deposit_files is not None and "file_name" in s.columns:
        raw_df = [deposit_files] if isinstance(deposit_files, str) else list(deposit_files)
        existing = {as_str(v) for v in s["file_name"].tolist() if not is_missing(v)}
        more: list[str] = []
        seen_more: set[str] = set()
        for item in raw_df:
            if is_missing(item):
                continue
            bn = os.path.basename(str(item).replace("\\", "/"))
            if bn not in existing and bn not in seen_more:
                seen_more.add(bn)
                more.append(bn)
        if more:
            add_data: dict[str, Any] = {}
            for col in s.columns:
                if col == "file_name":
                    add_data[col] = pd.Series(more, dtype="string")
                else:
                    dtype = s[col].dtype
                    if isinstance(dtype, pd.StringDtype) or dtype == "object":
                        add_data[col] = pd.Series([pd.NA] * len(more), dtype=dtype)
                    else:
                        try:
                            add_data[col] = pd.Series([pd.NA] * len(more), dtype=dtype)
                        except (TypeError, ValueError):
                            add_data[col] = pd.Series([None] * len(more), dtype=object)
            add = pd.DataFrame(add_data)
            s = pd.concat([s, add], ignore_index=True)
    return s


def _same_file_before(paths: Sequence[str | os.PathLike[str]]) -> list[bool]:
    """Which of *paths* hold the same bytes as an earlier file in *paths*.

    Port of ``R/scale-evidence.R::.same_file_before()``: only files of equal
    byte size are hashed (MD5).
    """
    sizes: list[int | None] = []
    size_counts: dict[int, int] = {}
    for p in paths:
        try:
            sz = os.path.getsize(p)
        except OSError:
            sz = None
        sizes.append(sz)
        if sz is not None:
            size_counts[sz] = size_counts.get(sz, 0) + 1

    seen_md5: set[str] = set()
    out: list[bool] = []
    for p, sz in zip(paths, sizes, strict=True):
        if sz is None or size_counts.get(sz, 0) < 2:
            out.append(False)
            continue
        try:
            h = hashlib.md5(Path(p).read_bytes(), usedforsecurity=False).hexdigest()
        except OSError:
            out.append(False)
            continue
        if h in seen_md5:
            out.append(True)
        else:
            seen_md5.add(h)
            out.append(False)
    return out


def _score_of_columns(score_of: Any, nm: Sequence[str]) -> list[str]:
    """The columns a stored score column is the mean or sum of.

    Port of ``R/scale-candidates.R::.score_of_columns()``: parses
    ``data_check``'s ``score_of`` string (e.g. ``"mean of 2 items: a and b"``
    or ``"sum of 7 items, ...: a to b"``) and returns the columns in file order.
    """
    if is_missing(score_of) or not isinstance(score_of, str):
        return []
    span = sub("^.*: ", "", score_of)
    ends = strsplit(span, " (and|to) ")
    if len(ends) != 2:
        return []
    nm_list = list(nm)
    try:
        a = nm_list.index(ends[0])
        b = nm_list.index(ends[1])
    except ValueError:
        return []
    if b <= a:
        return []
    if " and " in span:
        return [nm_list[a], nm_list[b]]
    return nm_list[a : b + 1]


def _code_statements_of(txt: Sequence[str], ext: str) -> list[dict[str, Any]]:
    """The statements of a code file: ``dict(text, line, comment)`` per statement.

    Port of ``R/scale-evidence.R::.code_statements_of()``.
    """
    out: list[dict[str, Any]] = []
    buf: list[str] = []
    start = 0
    depth = 0
    last_comment: str | None = None
    comment_line = -10
    comment_re = compile_r(r"^\s*(#|\*|//)")
    strip_comment_re = compile_r(r"^\s*(#+'?|\*+|//+)")
    inline_hash_re = compile_r(r"(^|\s)#.*$")
    cont_re = compile_r(r"(%>%|\|>|\+|-|\*|/|,|<-|=|&|\||\\)$")

    for i, raw_line in enumerate(txt, start=1):
        line = "" if is_missing(raw_line) else str(raw_line)
        if not buf:
            if not trimws(line):
                continue
            if comment_re.search(line) is not None:
                last_comment = trimws(strip_comment_re.sub("", line, count=1))
                comment_line = i
                continue
            start = i
        code = inline_hash_re.sub("", line, count=1)
        buf.append(code)
        depth += code.count("(") + code.count("[") - code.count(")") - code.count("]")
        t = trimws(code)
        if ext == "sps":
            done = t.endswith(".")
        elif ext == "do":
            done = not t.endswith("///")
        else:
            done = depth <= 0 and cont_re.search(t) is None
        if done or len(buf) >= 30:
            out.append(
                {
                    "text": " ".join(trimws(b) for b in buf),
                    "line": start,
                    "comment": last_comment if start - comment_line <= 3 else None,
                }
            )
            buf = []
            depth = 0
    return out


def _code_target(s: str) -> str | None:
    """The name a statement stores its result under, or ``None``.

    Port of ``R/scale-evidence.R::.code_target()``.
    """
    f = regexec(_TARGET_RE, s, perl=True)
    if f:
        return str(f[1])
    m = regextract(_LHS_ASSIGN_RE, s, perl=True)
    if m is None:
        return None
    words = regextract_all(r"[A-Za-z_][A-Za-z0-9_.]*", m)
    kept = _unique_preserve(w for w in words if w not in _TARGET_STOP)
    return kept[-1] if kept else None


def _code_name_vector(s: str) -> list[str]:
    """The names a statement assigns as a plain vector or name sequence.

    Port of ``R/scale-evidence.R::.code_name_vector()``.
    """
    rhs = sub(r"^[^(=<]*?(<-|(?<![=!<>])=(?!=))\s*", "", s, perl=True)
    if rhs == s:
        return []
    rhs = sub(r"[;\s]*$", "", rhs, perl=True)
    if grepl(_NAME_VEC_RE, rhs, perl=True):
        inner = sub(r"^(c|list)?\s*[([]", "", rhs)
        inner = sub(r"[])]$", "", inner)
        parts = [trimws(x) for x in strsplit(inner, ",", fixed=True)]
        return [gsub(r"""^["']|["']$""", "", x) for x in parts if x]
    if not grepl(r"^(paste0?|sprintf)\s*\(.*\)$", rhs):
        return []
    sq = _code_words(rhs, "")["sequences"]
    if len(sq) == 1:
        return list(sq[0]["names"])
    return []


def _code_written_sums(s: str) -> list[dict[str, Any]]:
    """Sums written out in a statement (``name <- a + b (+ ...)``).

    Port of ``R/scale-evidence.R::.code_written_sums()``.
    """
    s = gsub(r"[A-Za-z_.][A-Za-z0-9_.]*\$", "", s)
    s = gsub(r"""[A-Za-z_.][A-Za-z0-9_.]*\[\[?["']([^"']+)["']\]\]?""", r"\1", s)
    hits = regextract_all(_WRITTEN_SUM_RE, s, perl=True)
    out: list[dict[str, Any]] = []
    for h in hits:
        p = regexec(_WRITTEN_SUM_RE, h, perl=True)
        if len(p) >= 3:
            words = _unique_preserve(trimws(x) for x in strsplit(p[2], "+", fixed=True))
            out.append({"target": p[1], "words": words, "text": h})
    return out


def _code_measurement_models(txt: Sequence[str]) -> list[dict[str, Any]]:
    """Latent variables defined by a lavaan measurement model (``F =~ a + b + c``).

    Port of ``R/scale-evidence.R::.code_measurement_models()``.
    """
    inline_hash_re = compile_r(r"(^|\s)#.*$")
    code = [inline_hash_re.sub("", "" if is_missing(line) else str(line), count=1) for line in txt]
    all_txt = "\n".join(code)
    if "=~" not in all_txt:
        return []
    pat = compile_r(_MEASUREMENT_RE, perl=True)
    out: list[dict[str, Any]] = []
    for m in pat.finditer(all_txt):
        raw_items = [sub(r"^.*\*\s*", "", trimws(x)) for x in strsplit(m.group(2), "+", fixed=True)]
        out.append(
            {
                "target": m.group(1),
                "line": 1 + all_txt.count("\n", 0, m.start()),
                "items": _unique_preserve(raw_items),
                "text": gsub(r"\s+", " ", m.group(0)),
            }
        )
    return out


def _code_words(s: str, ext: str) -> dict[str, Any]:
    """Words, ranges, name stems, contains and name sequences of a statement.

    Port of ``R/scale-evidence.R::.code_words()``.
    """
    ids = [sub(r"[.]+$", "", w) for w in regextract_all(_ID_RE, s)]
    quoted = [
        gsub(r"""^["'`]|["'`]$""", "", w) for w in regextract_all(r"""["'`][^"'`]{1,80}["'`]""", s)
    ]

    rng_pat = compile_r(_RNG_DO_RE if ext == "do" else _RNG_DEFAULT_RE, perl=True)
    ranges = [[m.group(1), m.group(3)] for m in rng_pat.finditer(s)]

    raw_stems = regextract_all(_STEM_RE, s, perl=True)
    stems = _unique_preserve(sub(r"""^.*["']\^?""", "", x) for x in raw_stems)

    raw_contains = regextract_all(_CONTAINS_RE, s, perl=True)
    contains = _unique_preserve(sub(r"""^.*["']""", "", x) for x in raw_contains)

    sq = regextract_all(_SEQ_RE, s, perl=True)
    sequences: list[dict[str, list[str]]] = []
    for x in sq:
        q = [gsub(r"""^["']|["']$""", "", m) for m in regextract_all(r"""["'][^"']*["']""", x)]
        nm = regexec(r"([0-9]+)\s*:\s*([0-9]+)", x)
        if len(nm) < 3 or not q:
            sequences.append({"names": []})
            continue
        n0 = as_int(nm[1])
        n1 = as_int(nm[2])
        if n0 is None or n1 is None or abs(n1 - n0) > 500:
            sequences.append({"names": []})
            continue
        step = 1 if n1 >= n0 else -1
        seq_i = range(n0, n1 + step, step)
        if x.startswith("sprintf"):
            if q[0].replace("%%", "").count("%") != 1:
                sequences.append({"names": []})
                continue
            try:
                names = [q[0] % i for i in seq_i]
            except (TypeError, ValueError):
                names = []
        else:
            suffix = q[1] if len(q) > 1 and not x.startswith("paste(") else ""
            names = [f"{q[0]}{i}{suffix}" for i in seq_i]
        sequences.append({"names": names})

    return {
        "words": _unique_preserve([*ids, *quoted]),
        "ranges": ranges,
        "stems": stems,
        "contains": contains,
        "sequences": sequences,
    }


def _empty_statements_df(sets: dict[str, list[str]] | None = None) -> pd.DataFrame:
    import pandas as pd

    df = pd.DataFrame(
        {
            "code_file": pd.Series([], dtype="string"),
            "line": pd.Series([], dtype="Int64"),
            "kind": pd.Series([], dtype="string"),
            "target": pd.Series([], dtype="string"),
            "comment": pd.Series([], dtype="string"),
            "text": pd.Series([], dtype="string"),
            "words": pd.Series([], dtype=object),
            "ranges": pd.Series([], dtype=object),
            "stems": pd.Series([], dtype=object),
            "contains": pd.Series([], dtype=object),
            "sequences": pd.Series([], dtype=object),
        }
    )
    df.attrs["sets"] = {} if sets is None else sets
    return df


def _read_ipynb_lines(txt: Sequence[str]) -> list[str]:
    nb = json_loads("\n".join(txt))
    cells = field(nb, "cells")
    if not isinstance(cells, list):
        return []
    parts: list[str] = []
    for cell in cells:
        if isinstance(cell, dict) and cell.get("cell_type") == "code":
            src = cell.get("source")
            if isinstance(src, list):
                parts.extend(str(s) for s in src)
            elif isinstance(src, str):
                parts.append(src)
            parts.append("")
    lines: list[str] = []
    for part in parts:
        lines.extend(strsplit(part, "\n", fixed=True))
    return lines


def _code_file_statements(p: str) -> dict[str, Any]:
    """The score/reliability/model statements and name-vector sets of one code file.

    Port of ``R/scale-evidence.R::.code_file_statements()``.
    """
    from metacheck.codecheck.core import code_read

    out: list[dict[str, Any]] = []
    sets: list[dict[str, Any]] = []
    ext = Path(p).suffix.lstrip(".").lower()
    try:
        txt = list(code_read(p))
    except Exception:
        txt = []
    if not txt:
        return {"rows": out, "sets": sets}
    if ext == "ipynb":
        try:
            txt = _read_ipynb_lines(txt)
        except Exception:
            txt = []
        # a notebook without code cells has no lines (#891)
        if not txt:
            return {"rows": out, "sets": sets}

    def add_simple_row(
        line: int,
        kind: str,
        target: str | None,
        comment: str | None,
        text: str,
        words: list[str],
    ) -> None:
        out.append(
            {
                "code_file": p,
                "line": line,
                "kind": kind,
                "target": target,
                "comment": comment,
                "text": text[:300],
                "words": words,
                "ranges": [],
                "stems": [],
                "contains": [],
                "sequences": [],
            }
        )

    score_pat = compile_r(_CODE_SCORE_RE, perl=True, ignore_case=False)
    rowmean_start_pat = compile_r("^(rowmean|rowtotal)")
    summary_pat = compile_r(_CODE_ROW_SUMMARY_RE, perl=True)
    rowwise_pat = compile_r(_CODE_ROWWISE_RE, perl=True)
    rel_pat = compile_r(_CODE_RELIABILITY_RE, perl=True, ignore_case=True)

    for s in _code_statements_of(txt, ext):
        stext = s["text"]
        may_score = (
            score_pat.search(stext) is not None
            or rowmean_start_pat.search(stext.lower()) is not None
        ) and not (summary_pat.search(stext) is not None and rowwise_pat.search(stext) is None)
        is_score = may_score and not _code_score_only_counts(stext)
        is_rel = rel_pat.search(stext) is not None
        sums = _code_written_sums(stext) if "+" in stext else []
        for ws in sums:
            add_simple_row(s["line"], "score", ws["target"], s["comment"], ws["text"], ws["words"])

        assigns = "=" in stext or "<-" in stext
        target = None if ((is_rel and not is_score) or not assigns) else _code_target(stext)
        if not is_score and not is_rel and not sums and target is not None:
            vec = _code_name_vector(stext)
            sets.append({"target": target, "names": vec if len(vec) >= 2 else None})
        if not is_score and not is_rel:
            continue
        w = _code_words(stext, ext)
        out.append(
            {
                "code_file": p,
                "line": s["line"],
                "kind": "reliability" if is_rel else "score",
                "target": target,
                "comment": s["comment"],
                "text": stext[:300],
                "words": w["words"],
                "ranges": w["ranges"],
                "stems": w["stems"],
                "contains": w["contains"],
                "sequences": w["sequences"],
            }
        )

    for f in _code_measurement_models(txt):
        add_simple_row(f["line"], "measurement model", f["target"], None, f["text"], f["items"])

    return {"rows": out, "sets": sets}


def _code_score_statements(
    paths: str | os.PathLike[str] | Iterable[Any],
    max_files: int = 100,
    max_size: int = 2_000_000,
    max_total: int = 20_000_000,
) -> pd.DataFrame:
    """Statements of authors' scripts that compute scales or test reliability.

    Port of ``R/scale-evidence.R::.code_score_statements()``. Returns a data
    frame with columns ``code_file``, ``line``, ``kind`` (``"score"``,
    ``"reliability"`` or ``"measurement model"``), ``target``, ``comment``,
    ``text``, ``words``, ``ranges``, ``stems``, ``contains``, ``sequences``,
    and ``df.attrs["sets"]`` mapping assigned name-vector variables to their
    elements.
    """
    import pandas as pd

    from metacheck.module import _session_file_memo

    if isinstance(paths, str | os.PathLike):
        raw_paths: list[Any] = [paths]
    else:
        raw_paths = list(paths)

    valid_paths: list[str] = []
    for p in raw_paths:
        if is_missing(p):
            continue
        ps = os.fspath(p)
        if os.path.exists(ps):
            valid_paths.append(ps)
    if not valid_paths:
        return _empty_statements_df()

    dups = _same_file_before(valid_paths)
    valid_paths = [p for p, is_dup in zip(valid_paths, dups, strict=True) if not is_dup][:max_files]

    sizes: list[int] = []
    for p in valid_paths:
        try:
            sizes.append(os.path.getsize(p))
        except OSError:
            sizes.append(0)
    readable = [sz <= max_size for sz in sizes]
    if sum(sz for sz, ok in zip(sizes, readable, strict=True) if ok) > max_total:
        by_size = sorted((i for i, ok in enumerate(readable) if ok), key=lambda i: sizes[i])
        cum = 0
        for i in by_size:
            cum += sizes[i]
            if cum > max_total:
                readable[i] = False
    valid_paths = [p for p, ok in zip(valid_paths, readable, strict=True) if ok]

    rows: list[dict[str, Any]] = []
    sets: dict[str, list[str]] = {}

    for p in valid_paths:
        one = _session_file_memo(
            "code_score_statements",
            p,
            None,
            functools.partial(_code_file_statements, p),
        )
        rows.extend(one["rows"])
        for a in one["sets"]:
            if a["names"] is None:
                sets.pop(a["target"], None)
            else:
                sets[a["target"]] = list(a["names"])

    if not rows:
        return _empty_statements_df(sets)

    res = pd.DataFrame(
        {
            "code_file": pd.Series([r["code_file"] for r in rows], dtype="string"),
            "line": pd.Series([r["line"] for r in rows], dtype="Int64"),
            "kind": pd.Series([r["kind"] for r in rows], dtype="string"),
            "target": pd.Series([r["target"] for r in rows], dtype="string"),
            "comment": pd.Series([r["comment"] for r in rows], dtype="string"),
            "text": pd.Series([r["text"] for r in rows], dtype="string"),
            "words": pd.Series([r["words"] for r in rows], dtype=object),
            "ranges": pd.Series([r["ranges"] for r in rows], dtype=object),
            "stems": pd.Series([r["stems"] for r in rows], dtype=object),
            "contains": pd.Series([r["contains"] for r in rows], dtype=object),
            "sequences": pd.Series([r["sequences"] for r in rows], dtype=object),
        }
    )
    res.attrs["sets"] = sets
    return res


def _extract_st_field(st: Any, key: str, default: Any) -> Any:
    import pandas as pd

    if isinstance(st, pd.DataFrame):
        if len(st) == 0 or key not in st.columns:
            return default
        val = st[key].iat[0]
        return default if val is None else val
    if isinstance(st, Mapping):
        val = st.get(key, default)
        return default if val is None else val
    # pd.Series
    if key in st:
        val = st[key]
        return default if val is None else val
    return default


class _StatementLookup:
    """The names every script statement can take a column by (``.code_statement_lookup()``).

    Made once for all data files. ``rows`` gives, by name in small letters, the statements with
    that name: among its words, in the vectors it uses by name, or in its sequences. ``open`` holds
    the statements with a range, a stem or a text to search for, which can take more columns than
    they have names.
    """

    def __init__(self, st: pd.DataFrame) -> None:
        sets = st.attrs.get("sets") or {}
        self.rows: dict[str, list[int]] = {}
        self.open: list[int] = []
        for i, (words, sequences, *more) in enumerate(
            zip(
                *(st[c] for c in ("words", "sequences", "ranges", "stems", "contains")), strict=True
            )
        ):
            names = {str(w) for w in words if not is_missing(w)}
            names |= {str(x) for w in words if w in sets for x in sets[w]}
            names |= {str(x) for q in sequences for x in q.get("names") or ()}
            for w in names:
                self.rows.setdefault(w.lower(), []).append(i)
            if any(len(m) for m in more):
                self.open.append(i)

    def __deepcopy__(self, memo: Any) -> _StatementLookup:
        return self  # pandas copies a table's attrs with each row taken from it


def _code_statements_for(st: pd.DataFrame | None, nm: Sequence[str]) -> list[int]:
    """The rows of *st* that can use two or more of the columns *nm* (``.code_statements_for()``).

    Every other statement gives fewer than two by :func:`_code_statement_columns`, of which no set
    of columns is made. Comparing every statement with every data file took most of the time of
    codebook_check for a deposit with thousands of data files.
    """
    if st is None or not len(st):
        return []
    look = st.attrs.get("lookup")
    if look is None:
        look = st.attrs["lookup"] = _StatementLookup(st)
    hits: dict[int, int] = {}
    for w in {str(c).lower() for c in nm}:
        for i in look.rows.get(w, ()):
            hits[i] = hits.get(i, 0) + 1
    return sorted({i for i, k in hits.items() if k >= 2}.union(look.open))


def _code_statement_columns(
    st: Any,
    nm: Sequence[str],
    sets: Mapping[str, Sequence[str]] | None = None,
    copy_of: Mapping[str, str] | None = None,
) -> list[str]:
    """The columns of one data file that a script statement uses.

    Port of ``R/scale-evidence.R::.code_statement_columns()``. *st* may be a
    one-row DataFrame, a Series (one row of :func:`_code_score_statements`),
    or a mapping. Returns column names in the order of *nm*.
    """
    nm_list = [str(c) for c in nm]
    low_list = [c.lower() for c in nm_list]
    exact_idx: dict[str, int] = {}
    low_idx: dict[str, int] = {}
    for idx, (c, lc) in enumerate(zip(nm_list, low_list, strict=True)):
        exact_idx.setdefault(c, idx)
        low_idx.setdefault(lc, idx)

    def pick(words_in: Iterable[str]) -> list[str]:
        out: list[str] = []
        for w in words_in:
            if is_missing(w):
                continue
            ws = str(w)
            j = exact_idx.get(ws)
            if j is None:
                j = low_idx.get(ws.lower())
            if j is not None:
                out.append(nm_list[j])
        return out

    sets_map = sets or {}
    words = list(_extract_st_field(st, "words", []))
    used_sets = [w for w in _unique_preserve(words) if w in sets_map]
    seq_names: list[str] = []
    for sq in _extract_st_field(st, "sequences", []):
        if isinstance(sq, Mapping):
            seq_names.extend(sq.get("names") or [])
    set_names = [x for k in used_sets for x in sets_map[k]]
    cols = pick([*words, *set_names, *seq_names])

    for r in _extract_st_field(st, "ranges", []):
        if len(r) < 2:
            continue
        a = low_idx.get(str(r[0]).lower())
        b = low_idx.get(str(r[1]).lower())
        if a is not None and b is not None and a < b and b - a < 300:
            cols.extend(nm_list[a : b + 1])

    for s in _extract_st_field(st, "stems", []):
        ss = str(s)
        if len(ss) >= 2:
            sl = ss.lower()
            cols.extend(c for c, lc in zip(nm_list, low_list, strict=True) if lc.startswith(sl))

    for s in _extract_st_field(st, "contains", []):
        ss = str(s)
        if len(ss) >= 2:
            sl = ss.lower()
            cols.extend(c for c, lc in zip(nm_list, low_list, strict=True) if sl in lc)

    cols = _unique_preserve(cols)
    if copy_of:
        nm_set = set(nm_list)
        cols = _unique_preserve(mapped for c in cols if (mapped := copy_of.get(c, c)) in nm_set)

    tg = _extract_st_field(st, "target", None)
    if not is_missing(tg):
        tg_low = str(tg).lower()
        cols = [c for c in cols if c.lower() != tg_low]

    cols_set = set(cols)
    return [c for c in nm_list if c in cols_set]


def _base_scale_groups() -> pd.DataFrame:
    import pandas as pd

    return pd.DataFrame(
        {
            "source_file": pd.Series([], dtype="string"),
            "prefix": pd.Series([], dtype="string"),
            "scale": pd.Series([], dtype="string"),
            "confidence": pd.Series([], dtype="string"),
            "scale_source": pd.Series([], dtype="string"),
            "n_columns": pd.Series([], dtype="Int64"),
            "max_item": pd.Series([], dtype="Int64"),
            "totals_only": pd.Series([], dtype="boolean"),
            "columns": pd.Series([], dtype=object),
            "evidence": pd.Series([], dtype=object),
        }
    )


def _scale_groups_add_evidence(
    scale_groups: pd.DataFrame | None,
    previews: Mapping[str, pd.DataFrame | None] | None,
    columns_df: pd.DataFrame | None,
    code_files: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Add script and stored-score evidence to candidate scale groups.

    Port of ``R/scale-evidence.R::.scale_groups_add_evidence()``. Never mutates
    its inputs; returns a new DataFrame with the ``evidence`` list column
    populated and any split or newly evidenced groups appended.
    """
    import pandas as pd

    base = _base_scale_groups()
    if scale_groups is None:
        out = base
        saved_attrs: dict[Any, Any] = {}
    else:
        saved_attrs = dict(scale_groups.attrs)
        out = scale_groups.copy()
        out.index = pd.RangeIndex(len(out))
        if "columns" in out.columns:
            out["columns"] = pd.Series(
                [list(c) if isinstance(c, list | tuple) else [] for c in out["columns"]],
                dtype=object,
                index=out.index,
            )
        if "evidence" not in out.columns:
            out["evidence"] = pd.Series(
                [[] for _ in range(len(out))], dtype=object, index=out.index
            )
        else:
            out["evidence"] = pd.Series(
                [list(e) if isinstance(e, list) else [] for e in out["evidence"]],
                dtype=object,
                index=out.index,
            )

    if not previews:
        out.attrs.update(saved_attrs)
        return out

    cdf = columns_df if columns_df is not None else pd.DataFrame()
    n_cdf = len(cdf)

    def cdf_col(name: str) -> list[Any]:
        if name in cdf.columns:
            return cdf[name].tolist()
        return [None] * n_cdf

    cdf_files = cdf_col("source_file")
    cdf_cols = cdf_col("column_name")
    cdf_roles = cdf_col("role")
    cdf_copy_of = cdf_col("copy_of")
    cdf_score_of = cdf_col("score_of")
    cdf_pids = cdf_col("paper_id") if "paper_id" in cdf.columns else None

    statements_cache: dict[str, pd.DataFrame] = {}

    def statements_of(pid: Any) -> pd.DataFrame:
        key = "(no paper id)" if is_missing(pid) else str(pid)
        if key not in statements_cache:
            if code_files is None or len(code_files) == 0:
                paths: list[str] = []
            else:
                cf_pids = (
                    code_files["paper_id"].tolist()
                    if "paper_id" in code_files.columns
                    else [None] * len(code_files)
                )
                cf_paths = code_files["path"].tolist()
                paths = _unique_preserve(
                    str(p)
                    for cp, p in zip(cf_pids, cf_paths, strict=True)
                    if not is_missing(p)
                    and (is_missing(pid) or is_missing(cp) or str(cp) == str(pid))
                )
            statements_cache[key] = _code_score_statements(paths)
        return statements_cache[key]

    sg_files = [as_str(v) for v in out["source_file"]] if "source_file" in out.columns else []
    sg_prefixes = [as_str(v) for v in out["prefix"]] if "prefix" in out.columns else []
    sg_columns: list[list[str]] = (
        [[str(c) for c in cell] for cell in out["columns"]] if "columns" in out.columns else []
    )
    sg_n_columns: list[Any] = (
        out["n_columns"].tolist() if "n_columns" in out.columns else [len(c) for c in sg_columns]
    )
    sg_evidence: list[list[dict[str, Any]]] = [list(e) for e in out["evidence"]]

    new_rows: list[dict[str, Any]] = []

    for f, df in previews.items():
        if df is None or df.shape[1] < 2:
            continue
        nm = [str(c) for c in df.columns]
        here = [
            idx
            for idx in range(n_cdf)
            if not is_missing(cdf_files[idx]) and str(cdf_files[idx]) == f
        ]
        ident = {
            str(cdf_cols[idx])
            for idx in here
            if not is_missing(cdf_roles[idx]) and str(cdf_roles[idx]) == "identifier"
        }
        copy_of = {
            str(cdf_cols[idx]): str(cdf_copy_of[idx])
            for idx in here
            if not is_missing(cdf_copy_of[idx]) and not is_missing(cdf_cols[idx])
        }
        pid = cdf_pids[here[0]] if (here and cdf_pids is not None) else None

        sets: dict[str, list[str]] = {}
        ev: dict[str, list[dict[str, Any]]] = {}

        def add(
            cols_in: Sequence[str],
            entry: dict[str, Any],
            _ident: set[str] = ident,
            _sets: dict[str, list[str]] = sets,
            _ev: dict[str, list[dict[str, Any]]] = ev,
        ) -> None:
            cleaned = _unique_preserve(c for c in cols_in if c not in _ident)
            if len(cleaned) < 2:
                return
            key = "\x01".join(sorted(cleaned))
            if key not in _sets:
                _sets[key] = cleaned
                _ev[key] = []
            _ev[key].append(entry)

        st = statements_of(pid)
        st_sets = st.attrs.get("sets", {})
        for i in _code_statements_for(st, nm):
            st_row = st.iloc[i]
            cols = _code_statement_columns(st_row, nm, st_sets, copy_of)
            raw_ev: dict[str, Any] = {
                "source": "script",
                "file": os.path.basename(str(st_row["code_file"]).replace("\\", "/")),
                "line": int(st_row["line"]) if not is_missing(st_row["line"]) else None,
                "kind": as_str(st_row["kind"]),
                "target": as_str(st_row["target"]),
                "comment": as_str(st_row["comment"]),
                "text": as_str(st_row["text"]),
            }
            add(cols, {k: v for k, v in raw_ev.items() if not is_missing(v)})

        for idx in here:
            so = cdf_score_of[idx]
            if is_missing(so):
                continue
            cols = _score_of_columns(str(so), nm)
            if not cols:
                continue
            add(
                cols,
                {
                    "source": "score column",
                    "column": as_str(cdf_cols[idx]),
                    "text": str(so),
                },
            )

        if not sets:
            continue

        gi = [g for g, sf in enumerate(sg_files) if sf == f]
        split_into: dict[int, list[str]] = {}
        for k, s_cols in sets.items():
            s_set = set(s_cols)
            j_vals = [len(s_set & set(sg_columns[g])) / len(s_set | set(sg_columns[g])) for g in gi]
            if j_vals and max(j_vals) >= 0.8:
                best_g = gi[j_vals.index(max(j_vals))]
                sg_evidence[best_g] = [*sg_evidence[best_g], *ev[k]]
                continue
            inside = [g for g in gi if s_set.issubset(set(sg_columns[g]))]
            if inside:
                split_into.setdefault(inside[0], []).append(k)
                continue
            grouped = {c for g in gi for c in sg_columns[g]}
            unmapped_share = sum(1 for c in s_cols if c not in grouped) / len(s_cols)
            if len(s_cols) == 2 or unmapped_share >= 0.5:
                s_ordered = [c for c in nm if c in s_set]
                targets = [
                    e["target"] for e in ev[k] if "target" in e and not is_missing(e["target"])
                ]
                new_rows.append(
                    {
                        "source_file": f,
                        "prefix": targets[0] if targets else s_ordered[0],
                        "columns": s_ordered,
                        "evidence": list(ev[k]),
                        "from": None,
                    }
                )

        for g, ks in split_into.items():
            g_cols = sg_columns[g]
            ks_sorted = sorted(ks, key=lambda key: -len(sets[key]))
            taken: set[str] = set()
            parts: list[dict[str, Any]] = []
            for k in ks_sorted:
                if any(c in taken for c in sets[k]):
                    continue
                taken.update(sets[k])
                s_set = set(sets[k])
                parts.append({"cols": [c for c in g_cols if c in s_set], "ev": list(ev[k])})
            rest = [c for c in g_cols if c not in taken]
            if len(rest) >= 2:
                parts.append({"cols": rest, "ev": []})
            sg_columns[g] = parts[0]["cols"]
            sg_n_columns[g] = len(parts[0]["cols"])
            sg_evidence[g] = [*sg_evidence[g], *parts[0]["ev"]]
            new_rows.extend(
                {
                    "source_file": f,
                    "prefix": sg_prefixes[g],
                    "columns": p["cols"],
                    "evidence": p["ev"],
                    "from": g,
                }
                for p in parts[1:]
            )

    out["columns"] = pd.Series(sg_columns, dtype=object, index=out.index)
    if "n_columns" in out.columns:
        out["n_columns"] = pd.Series(sg_n_columns, dtype="Int64", index=out.index)
    out["evidence"] = pd.Series(sg_evidence, dtype=object, index=out.index)

    if not new_rows:
        out.attrs.update(saved_attrs)
        return out

    col_order = list(out.columns)
    row_dicts: list[dict[str, Any]] = [
        {col: out[col].iat[i] for col in col_order} for i in range(len(out))
    ]
    for r in new_rows:
        from_idx = r["from"]
        row_d: dict[str, Any]
        if from_idx is not None:
            row_d = {col: out[col].iat[from_idx] for col in col_order}
        else:
            row_d = dict.fromkeys(col_order, pd.NA)
            if "totals_only" in row_d:
                row_d["totals_only"] = False
        row_d["source_file"] = r["source_file"]
        row_d["prefix"] = r["prefix"]
        row_d["columns"] = r["columns"]
        row_d["n_columns"] = len(r["columns"])
        row_d["evidence"] = r["evidence"]
        row_dicts.append(row_d)

    # Preserve column dtypes from `out` (with nullable dtypes where applicable)
    built: dict[str, Any] = {}
    for col in col_order:
        vals = [rd[col] for rd in row_dicts]
        if col in ("columns", "evidence"):
            built[col] = pd.Series(vals, dtype=object)
        else:
            orig_dtype = out[col].dtype
            if col in ("source_file", "prefix", "scale", "confidence", "scale_source"):
                built[col] = pd.Series(
                    [pd.NA if is_missing(v) else as_str(v) for v in vals], dtype="string"
                )
            elif col in ("n_columns", "max_item"):
                built[col] = pd.Series(
                    [pd.NA if is_missing(v) else as_int(v) for v in vals], dtype="Int64"
                )
            elif col == "totals_only":
                built[col] = pd.Series(
                    [pd.NA if is_missing(v) else bool(v) for v in vals], dtype="boolean"
                )
            else:
                try:
                    built[col] = pd.Series(vals, dtype=orig_dtype)
                except Exception:
                    built[col] = pd.Series(vals, dtype=object)

    res = pd.DataFrame(built, index=pd.RangeIndex(len(row_dicts)))
    res.attrs.update(saved_attrs)
    return res
