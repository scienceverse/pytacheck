"""Candidate sets of columns for psychometric scales (port of ``R/scale-candidates.R``).

Proposes candidate column sets from multiple sources (prefix groups, numbered
names, word starts, answer ranges, value labels, shared label starts, questions,
authors' scripts, jamovi formulas, other files' groups, pair names, non-final
number templates, gapped range runs, and stored score columns), pools
overlapping sets by Jaccard similarity, computes column/answer/file properties,
scores candidates with the fitted logistic regression weights
(:mod:`metacheck.datacheck.scale_rule_weights`), and selects non-overlapping
scales (:func:`_scale_groups_by_rule`). Also identifies rating columns left out
of every chosen scale (:func:`_scale_unassigned_items`).
"""

from __future__ import annotations

import contextlib
import functools
import math
import os
import re
import zipfile
from collections.abc import Collection, Iterable, Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck._r.base import as_character, r_round, r_sort_key
from metacheck._r.regex import grepl, regextract_all, strsplit, sub
from metacheck._values import as_float, as_int, as_str, field, is_missing, is_true
from metacheck.datacheck._relations import _item_runs
from metacheck.datacheck.scale_evidence import (
    _code_measurement_models,
    _code_score_statements,
    _code_statement_columns,
    _code_statements_for,
    _same_file_before,
    _score_of_columns,
)
from metacheck.datacheck.scale_names import _common_start
from metacheck.datacheck.scale_reliability import _reversed_items, _scale_reliability
from metacheck.datacheck.scale_rule_weights import _SCALE_RULE_WEIGHTS

if TYPE_CHECKING:
    import numpy as np
    import pandas as pd

__all__ = [
    "_SCALE_CANDIDATE_SOURCES",
    "_SCALE_DOC_RE",
    "_SCALE_WEAK_SOURCES",
    "_analysis_item_sets",
    "_call_name_lists",
    "_code_name_index",
    "_code_uses_name",
    "_common_start",
    "_decimals_of",
    "_formula_names",
    "_jaccard",
    "_jaccard_matrix",
    "_jasp_item_sets",
    "_label_start_sets",
    "_name_all_but_last",
    "_name_first_part",
    "_name_parts",
    "_name_template",
    "_norm_name",
    "_number_pos_sets",
    "_numeric_matrix",
    "_omv_formulas",
    "_omv_item_sets",
    "_runs_gap",
    "_runs_of",
    "_scale_candidate_properties",
    "_scale_candidate_sets",
    "_scale_candidate_sources",
    "_scale_candidates_pool",
    "_scale_candidates_select",
    "_scale_doc_re",
    "_scale_file_features",
    "_scale_groups_by_rule",
    "_scale_groups_mark_totals",
    "_scale_rule_probability",
    "_scale_rule_signals",
    "_scale_set_is_scores",
    "_scale_unassigned_items",
    "_scale_weak_sources",
    "_score_of_columns",
    "_stored_score_of",
    "_two_letters",
    "_waves_set",
]

# The sources, in the order their sets are pooled: a candidate takes the
# columns of the first set that makes it.
_SCALE_CANDIDATE_SOURCES: tuple[str, ...] = (
    "kept",
    "dropped",
    "number_any",
    "word_start",
    "same_range",
    "value_labels",
    "label_start",
    "question",
    "script_score",
    "script_reliability",
    "script_measurement",
    "analysis_reliability",
    "analysis_measurement",
    "omv_formula",
    "other_file",
    "pair_name",
    "number_pos",
    "range_gap",
    "score_col",
)
_scale_candidate_sources = _SCALE_CANDIDATE_SOURCES

# The sources whose sets are weak evidence alone: weighed with the file's
# share of rating columns.
_SCALE_WEAK_SOURCES: tuple[str, ...] = (
    "number_any",
    "word_start",
    "same_range",
    "value_labels",
    "label_start",
    "question",
    "pair_name",
    "number_pos",
    "range_gap",
)
_scale_weak_sources = _SCALE_WEAK_SOURCES

# Words in a file name that suggest a questionnaire, materials or a codebook.
_SCALE_DOC_RE = (
    "questionnaire|survey|material|measure|item|instrument|scale|"
    "fragebogen|appendix|supplement|codebook|stimuli|method"
)
_scale_doc_re = _SCALE_DOC_RE


def _unique_preserve(items: Iterable[Any]) -> list[Any]:
    return list(dict.fromkeys(items))


def _col_as_chr(df: pd.DataFrame | None, col: str, length: int) -> list[str | None]:
    if df is None or col not in df.columns:
        return [None] * length
    out: list[str | None] = []
    for v in df[col].tolist():
        if is_missing(v):
            out.append(None)
        elif isinstance(v, bool):
            out.append("TRUE" if v else "FALSE")
        else:
            out.append(str(as_character(v)))
    return out


def _file_ext(path: str) -> str:
    base = os.path.basename(path.replace("\\", "/"))
    m = re.search(r"\.([A-Za-z0-9]+)$", base)
    return m.group(1) if m else ""


# -----------------------------------------------------------------------------
# Small set, name and run helpers
# -----------------------------------------------------------------------------


def _jaccard(a: Sequence[Any], b: Sequence[Any]) -> float:
    """Jaccard similarity of two sets (port of ``.jaccard()``)."""
    sa = set(a)
    sb = set(b)
    u = len(sa | sb)
    return 0.0 if u == 0 else len(sa & sb) / u


def _jaccard_matrix(sets: Sequence[Sequence[Any]]) -> np.ndarray[Any, np.dtype[np.float64]]:
    """Jaccard similarities of all pairs of sets as an ``n x n`` matrix (``.jaccard_matrix()``)."""
    import numpy as np

    uniq_sets = [list(dict.fromkeys(s)) for s in sets]
    n = len(uniq_sets)
    if n == 0:
        return np.zeros((0, 0), dtype=np.float64)
    vocab: dict[Any, int] = {}
    for s in uniq_sets:
        for item in s:
            if item not in vocab:
                vocab[item] = len(vocab)
    m = np.zeros((n, len(vocab)), dtype=np.float64)
    for i, s in enumerate(uniq_sets):
        for item in s:
            m[i, vocab[item]] = 1.0
    inter = m @ m.T
    size = np.array([len(s) for s in uniq_sets], dtype=np.float64)
    uni = size[:, None] + size[None, :] - inter
    with np.errstate(divide="ignore", invalid="ignore"):
        j_mat = np.where(uni == 0.0, 0.0, inter / np.where(uni == 0.0, 1.0, uni))
    return np.asarray(j_mat, dtype=np.float64)


def _norm_name(x: str | Sequence[Any]) -> Any:
    """Names compared without case and without anything but letters and digits (``.norm_name()``)."""
    if isinstance(x, str):
        return re.sub(r"[^a-z0-9]", "", x.lower())
    return [
        "" if is_missing(v) else re.sub(r"[^a-z0-9]", "", str(as_character(v)).lower()) for v in x
    ]


def _name_parts(x: str | Sequence[str]) -> list[list[str]]:
    """The parts of names, split at brackets, dots, underscores, spaces and dashes."""
    seq = [x] if isinstance(x, str) else [str(v) for v in x]
    return [list(strsplit(s, r"[\[\]._ -]+", perl=True)) for s in seq]


def _name_first_part(nm: Sequence[str]) -> list[str | None]:
    """The first part of a name of at least 2 parts, else ``None`` (``.name_first_part()``)."""
    return [p[0] if len(p) >= 2 else None for p in _name_parts(nm)]


def _name_all_but_last(nm: Sequence[str]) -> list[str | None]:
    """All parts of a name but the last, for a name of at least 2 parts, else ``None``."""
    return ["_".join(p[:-1]) if len(p) >= 2 else None for p in _name_parts(nm)]


def _two_letters(k: Sequence[str | None]) -> list[str | None]:
    """A key with at least 2 letters, in lower case, else ``None`` (``.two_letters()``)."""
    out: list[str | None] = []
    for v in k:
        if is_missing(v):
            out.append(None)
        else:
            s = str(v)
            out.append(s.lower() if len(re.sub(r"[^A-Za-z]", "", s)) >= 2 else None)
    return out


def _name_template(nm: str | Sequence[str]) -> Any:
    """Name with its last number replaced by ``#``, for names with a letter and a number."""
    single = isinstance(nm, str)
    seq = [nm] if single else [str(s) for s in nm]
    out: list[str | None] = []
    for s in seq:
        tmpl = str(sub(r"[0-9]+([^0-9]*)$", r"#\1", s))
        if "#" not in tmpl or not re.search(r"[A-Za-z]", tmpl):
            out.append(None)
        else:
            out.append(tmpl)
    return out[0] if single else out


def _runs_of(key: Sequence[Any], nm: Sequence[str], n: int = 3) -> list[list[str]]:
    """Runs of at least *n* neighbouring columns with the same key, as names (``.runs_of()``)."""
    clean_key = [None if is_missing(v) else v for v in key]
    return [[str(nm[i]) for i in run] for run in _item_runs(clean_key, n)]


def _runs_gap(key: Sequence[Any], nm: Sequence[str], n: int = 3, gap: int = 2) -> list[list[str]]:
    """Runs of >= *n* columns with the same key skipping 1..*gap* other columns (``.runs_gap()``)."""
    out: list[list[str]] = []
    clean = [None if is_missing(v) else v for v in key]
    seen_keys: list[Any] = []
    pos_by_key: dict[Any, list[int]] = {}
    for idx, k in enumerate(clean):
        if k is None:
            continue
        if k not in pos_by_key:
            seen_keys.append(k)
            pos_by_key[k] = []
        pos_by_key[k].append(idx)
    for k in seen_keys:
        p = pos_by_key[k]
        if len(p) < n:
            continue
        block: list[int] = [p[0]]
        blocks: list[list[int]] = []
        for idx in p[1:]:
            if idx - block[-1] > gap + 1:
                blocks.append(block)
                block = [idx]
            else:
                block.append(idx)
        blocks.append(block)
        out.extend(
            [str(nm[i]) for i in b] for b in blocks if len(b) >= n and (b[-1] - b[0] + 1) > len(b)
        )
    return out


def _label_start_sets(lab: Sequence[Any], nm: Sequence[str], n: int = 3) -> list[list[str]]:
    """Runs of >= *n* neighbouring columns sharing a label prefix >= 15 chars up to a separator."""
    length = len(lab)
    if length < n:
        return []
    pk: list[str | None] = [None] * (length - 1)
    for i in range(length - 1):
        a = lab[i]
        b = lab[i + 1]
        if is_missing(a) or is_missing(b):
            continue
        sa, sb = str(a), str(b)
        m = min(len(sa), len(sb))
        if m == 0:
            continue
        d = m
        for idx in range(m):
            if sa[idx] != sb[idx]:
                d = idx
                break
        prefix = re.sub(r"[^:?.)\]-]*$", "", sa[:d])
        if len(prefix) >= 15:
            pk[i] = prefix
    out: list[list[str]] = []
    for run in _item_runs(pk, 1):
        cols = [str(nm[idx]) for idx in [*run, run[-1] + 1]]
        if len(cols) >= n:
            out.append(cols)
    return out


def _number_pos_sets(nm: Sequence[str]) -> list[list[str]]:
    """Groups of >= 3 names identical apart from a number that is not their last (``.number_pos_sets()``)."""
    groups: dict[str, list[int]] = {}
    for j, s in enumerate(nm):
        s_str = str(s)
        matches = list(re.finditer(r"[0-9]+", s_str))
        if len(matches) < 2:
            continue
        for m in matches[:-1]:
            tl = f"{s_str[: m.start()]}#{s_str[m.end() :]}"
            if re.search(r"[A-Za-z]", tl):
                groups.setdefault(tl.lower(), []).append(j)
    out: list[list[str]] = []
    for key in sorted(groups, key=r_sort_key):
        idxs = sorted(set(groups[key]))
        if len(idxs) >= 3:
            out.append([str(nm[i]) for i in idxs])
    return out


def _omv_formulas(path: str | os.PathLike[str]) -> list[str]:
    """Formulas of computed variables of a jamovi ``.omv`` file (``.omv_formulas()``)."""
    from metacheck.statout.jasp import _read_archive_json

    p = Path(path)
    if not p.is_file():
        return []
    try:
        with zipfile.ZipFile(p) as zf, zf.open("metadata.json") as fh:
            meta = _read_archive_json(fh)
    except Exception:
        return []
    fields = field(meta, "dataSet", "fields")
    if not isinstance(fields, list):
        return []
    out: list[str] = []
    for entry in fields:
        f = field(entry, "formula")
        if isinstance(f, str) and f:
            out.append(f)
    return out


def _flatten_chr(v: Any) -> list[str]:
    if v is None:
        return []
    if isinstance(v, Mapping):
        if v.get("value") is not None:
            return _flatten_chr(v["value"])
        out: list[str] = []
        for val in v.values():
            out.extend(_flatten_chr(val))
        return out
    if isinstance(v, list | tuple):
        out = []
        for item in v:
            out.extend(_flatten_chr(item))
        return out
    if isinstance(v, bool):
        return ["TRUE" if v else "FALSE"]
    return [str(v)]


def _analysis_item_sets(
    path: str | os.PathLike[str],
    max_analyses: int = 200,
) -> list[dict[str, Any]]:
    """Item sets of reliability, CFA, and SEM analyses stored in a JASP or jamovi file.

    Port of ``R/scale-candidates.R::.analysis_item_sets()``.
    """
    p = Path(path)
    if not p.is_file():
        return []
    ext = _file_ext(os.fspath(p)).lower()
    try:
        if ext == "jasp":
            out = _jasp_item_sets(p, max_analyses)
        elif ext == "omv":
            out = _omv_item_sets(p, max_analyses)
        else:
            out = []
    except Exception:
        out = []
    return [s for s in out if len(s.get("items", ())) >= 2]


def _jasp_item_sets(
    path: str | os.PathLike[str],
    max_analyses: int = 200,
) -> list[dict[str, Any]]:
    """Item sets of a ``.jasp`` file's ``analyses.json`` (port of ``.jasp_item_sets()``)."""
    from metacheck.statout.jasp import _read_archive_json

    with zipfile.ZipFile(path) as zf:
        if "analyses.json" not in zf.namelist():
            return []
        with zf.open("analyses.json") as fh:
            a = _read_archive_json(fh)
    raw_al = field(a, "analyses") if isinstance(a, Mapping) else None
    if raw_al is None:
        raw_al = a
    if isinstance(raw_al, Mapping):
        al = list(raw_al.values())[:max_analyses]
    elif isinstance(raw_al, list):
        al = raw_al[:max_analyses]
    else:
        al = []

    out: list[dict[str, Any]] = []
    for x in al:
        if not isinstance(x, Mapping):
            continue
        nm = str(field(x, "name") or "")
        op = field(x, "options")
        if not isinstance(op, Mapping):
            op = {}
        if grepl("reliab", nm, ignore_case=True) and field(op, "variables") is not None:
            out.append({"kind": "reliability", "items": _flatten_chr(field(op, "variables"))})
        elif nm == "confirmatoryFactorAnalysis":
            factors = field(op, "factors") or []
            if isinstance(factors, Mapping):
                factors = list(factors.values())
            out.extend(
                {"kind": "measurement", "items": _flatten_chr(field(f, "indicators"))}
                for f in factors
                if isinstance(f, Mapping)
            )
        elif grepl("^SEM", nm):
            models = field(op, "models")
            if not models:
                models = [op]
            elif isinstance(models, Mapping):
                models = list(models.values())
            for m in models:
                if not isinstance(m, Mapping):
                    continue
                syn = field(m, "syntax")
                if syn is None:
                    syn = field(m, "model")
                if isinstance(syn, Mapping):
                    syn = field(syn, "modelOriginal") or field(syn, "model")
                if not isinstance(syn, str):
                    continue
                out.extend(
                    {"kind": "measurement", "items": list(f["items"])}
                    for f in _code_measurement_models(syn.split("\n"))
                )
    return out


def _call_name_lists(syn: str, arg: str) -> list[list[str]]:
    """Lists of names passed to ``arg = vars(...)`` or ``arg = c(...)`` in an R call.

    Port of ``R/scale-candidates.R::.call_name_lists()``.
    """
    pat = re.compile(rf"\b{arg}\s*=\s*(?:vars|c)\s*\(")
    out: list[list[str]] = []
    n = len(syn)
    for m in pat.finditer(syn):
        open_idx = m.end() - 1
        depth = 0
        end_idx = n - 1
        for k in range(open_idx, n):
            ch = syn[k]
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    end_idx = k
                    break
        inner = syn[open_idx + 1 : end_idx]
        items: list[str] = []
        for part in inner.split(","):
            s = part.strip()
            s = re.sub(r"""^[`"']|[`"']$""", "", s)
            if s:
                items.append(s)
        out.append(items)
    return out


def _omv_item_sets(
    path: str | os.PathLike[str],
    max_analyses: int = 200,
) -> list[dict[str, Any]]:
    """Item sets of a ``.omv`` file's analyses (port of ``.omv_item_sets()``)."""
    from metacheck.statout.omv import _PRINTABLE, _omv_extract_syntax

    out: list[dict[str, Any]] = []
    with zipfile.ZipFile(path) as zf:
        entries = [
            info
            for info in zf.infolist()
            if os.path.basename(info.filename.replace("\\", "/")) == "analysis"
        ][:max_analyses]
        for info in entries:
            raw = zf.read(info)
            txt = raw.translate(_PRINTABLE).decode("ascii")
            syn = _omv_extract_syntax(txt)
            fn = str(sub(r"^[A-Za-z0-9.]+::([A-Za-z0-9_.]+).*$", r"\1", syn))
            if fn == "reliability":
                v = _call_name_lists(syn, "vars")
                if v:
                    out.append({"kind": "reliability", "items": v[0]})
            elif fn == "cfa":
                out.extend(
                    {"kind": "measurement", "items": v} for v in _call_name_lists(syn, "vars")
                )
            if "=~" in syn:
                model = syn.replace("\\n", "\n")
                out.extend(
                    {"kind": "measurement", "items": list(f["items"])}
                    for f in _code_measurement_models(model.split("\n"))
                )
    return out


def _formula_names(f: str) -> list[str]:
    """Column names referenced in a jamovi formula: backtick-quoted, then bare (``.formula_names()``)."""
    bt = [m.group(0).replace("`", "") for m in re.finditer(r"`[^`]+`", f)]
    rest = re.sub(r"`[^`]+`", " ", f)
    bare = re.findall(r"[A-Za-z_.][A-Za-z0-9_.]*", rest)
    return list(dict.fromkeys([*bt, *bare]))


# -----------------------------------------------------------------------------
# Candidate generation and pooling
# -----------------------------------------------------------------------------


def _sets_and_infos(
    obj: Mapping[Any, Sequence[str]] | Sequence[Sequence[str]] | None,
) -> tuple[list[Sequence[str]], list[str | None]]:
    if obj is None:
        return [], []
    if isinstance(obj, Mapping):
        return list(obj.values()), [str(k) if not is_missing(k) else None for k in obj]
    return list(obj), [None] * len(obj)


def _scale_candidate_sets(
    nm: Sequence[str],
    columns: pd.DataFrame,
    labels: pd.DataFrame | None = None,
    kept: Mapping[Any, Sequence[str]] | Sequence[Sequence[str]] | None = None,
    dropped: Mapping[Any, Sequence[str]] | Sequence[Sequence[str]] | None = None,
    other: Sequence[Sequence[str]] | None = None,
    code_files: Sequence[str | os.PathLike[str]] = (),
    omv_files: Sequence[str | os.PathLike[str]] = (),
    jasp_files: Sequence[str | os.PathLike[str]] = (),
    code_statements: pd.DataFrame | None = None,
    max_cols: int = 200,
) -> pd.DataFrame:
    """Sets of columns that may form a scale, by the source that proposes them.

    Port of ``R/scale-candidates.R::.scale_candidate_sets()``.
    """
    import pandas as pd

    names = [str(x) for x in nm]
    n_nm = len(names)
    roles = _col_as_chr(columns, "role", n_nm)
    copy_of = _col_as_chr(columns, "copy_of", n_nm)
    score_of = _col_as_chr(columns, "score_of", n_nm)
    ident = {
        names[i]
        for i in range(n_nm)
        if roles[i] == "identifier"
        or (copy_of[i] is not None and copy_of[i] != "")
        or (score_of[i] is not None and score_of[i] != "")
    }
    nm_pos_orig: dict[str, int] = {}
    for idx, c in enumerate(names):
        nm_pos_orig.setdefault(c, idx)
    nm_set = set(names)

    def original(seq: Sequence[str]) -> list[str]:
        cur = [str(c) for c in seq]
        for _ in range(3):
            nxt: list[str] = []
            for c in cur:
                pos = nm_pos_orig.get(c)
                o = copy_of[pos] if pos is not None else None
                nxt.append(o if (o is not None and o != "" and o in nm_set) else c)
            cur = nxt
        return list(dict.fromkeys(cur))

    rows_source: list[str] = []
    rows_info: list[str | None] = []
    rows_cols: list[list[str]] = []

    def add(
        source: str,
        sets: Sequence[Sequence[str]],
        info: Sequence[str | None] | str | None = None,
        copies: bool = False,
    ) -> None:
        if not sets:
            return
        if info is None or isinstance(info, str):
            infos: list[str | None] = [info] * len(sets)
        else:
            info_list = list(info)
            infos = [info_list[i % len(info_list)] if info_list else None for i in range(len(sets))]
        for i, s in enumerate(sets):
            resolved = original(s) if copies else [str(c) for c in s]
            allowed = set(resolved) - ident
            cols = [c for c in names if c in allowed]
            if len(cols) < 2 or len(cols) > max_cols:
                continue
            rows_source.append(source)
            rows_info.append(infos[i])
            rows_cols.append(cols)

    kept_sets, kept_info = _sets_and_infos(kept)
    dropped_sets, dropped_info = _sets_and_infos(dropped)
    add("kept", kept_sets, kept_info)
    add("dropped", dropped_sets, dropped_info)

    rk: list[str | None] = [None] * n_nm
    tmpl: list[str | None] = [None] * n_nm
    if n_nm:
        tmpl = _name_template(names)
        by_tmpl: dict[str, list[str]] = {}
        for col, t in zip(names, tmpl, strict=True):
            if t is not None:
                by_tmpl.setdefault(t, []).append(col)
        add(
            "number_any",
            [by_tmpl[k] for k in sorted(by_tmpl, key=r_sort_key) if len(by_tmpl[k]) >= 3],
        )
        add(
            "word_start",
            [
                *_runs_of(_two_letters(_name_first_part(names)), names),
                *_runs_of(_two_letters(_name_all_but_last(names)), names),
            ],
        )
        mn = [as_float(v) for v in _col_as_chr(columns, "min", n_nm)]
        mx = [as_float(v) for v in _col_as_chr(columns, "max", n_nm)]
        rk = [
            f"{as_character(lo)} {as_character(hi)}"
            if (
                lo is not None
                and hi is not None
                and math.isfinite(lo)
                and math.isfinite(hi)
                and hi > lo
            )
            else None
            for lo, hi in zip(mn, mx, strict=True)
        ]
        add("same_range", _runs_of(rk, names))
        vl = [
            v if (v is not None and v != "") else None
            for v in _col_as_chr(labels, "value_labels", n_nm)
        ]
        add("value_labels", _runs_of(vl, names))
        add("label_start", _label_start_sets(_col_as_chr(labels, "label", n_nm), names))
        q = [
            v if (v is not None and len(v) >= 10) else None
            for v in _col_as_chr(labels, "question", n_nm)
        ]
        add("question", _runs_of(q, names))

    if (code_files or code_statements is not None) and n_nm:
        if code_statements is not None:
            st: pd.DataFrame | None = code_statements
        else:
            try:
                st = _code_score_statements(code_files)
            except Exception:
                st = None
        if st is not None and len(st) > 0:
            st_sets = st.attrs.get("sets")
            for i in _code_statements_for(st, names):
                st_row = st.iloc[i]
                cols = _code_statement_columns(st_row, names, st_sets)
                kind = as_str(st_row["kind"])
                src = (
                    "script_score"
                    if kind == "score"
                    else ("script_reliability" if kind == "reliability" else "script_measurement")
                )
                add(src, [cols], copies=True)

    if omv_files and n_nm:
        low = [c.lower() for c in names]
        for path in omv_files:
            for f in _omv_formulas(path):
                fnames = {x.lower() for x in _formula_names(f)}
                add(
                    "omv_formula",
                    [[c for c, lo in zip(names, low, strict=True) if lo in fnames]],
                    copies=True,
                )

    analysis_files = [*omv_files, *jasp_files]
    if analysis_files and n_nm:
        low = [c.lower() for c in names]
        for path in analysis_files:
            for s_item in _analysis_item_sets(path):
                item_low = {str(x).lower() for x in s_item["items"]}
                kind_src = (
                    "analysis_reliability"
                    if s_item["kind"] == "reliability"
                    else "analysis_measurement"
                )
                add(
                    kind_src,
                    [[c for c, lo in zip(names, low, strict=True) if lo in item_low]],
                    copies=True,
                )

    if other and n_nm:
        key = _norm_name(names)
        other_sets: list[list[str]] = []
        for g in other:
            gset = set(_norm_name(g))
            matched = [c for c, k in zip(names, key, strict=True) if k in gset]
            if len(matched) >= 3:
                other_sets.append(matched)
        add("other_file", other_sets)

    if n_nm:
        by_tmpl2: dict[str, list[str]] = {}
        for col, t in zip(names, tmpl, strict=True):
            if t is not None:
                by_tmpl2.setdefault(t, []).append(col)
        pr = [by_tmpl2[k] for k in sorted(by_tmpl2, key=r_sort_key) if len(by_tmpl2[k]) == 2]
        parts = _name_parts(names)
        last = [p[-1] if p else "" for p in parts]
        abl_raw = _two_letters(_name_all_but_last(names))
        abl = [
            None if re.search(r"[0-9]$", lp) else ab for lp, ab in zip(last, abl_raw, strict=True)
        ]
        pr2 = [x for x in _runs_of(abl, names, n=2) if len(x) == 2]
        nm_pos: dict[str, int] = {}
        for idx, c in enumerate(names):
            nm_pos.setdefault(c, idx)
        pair_keep = [
            x
            for x in [*pr, *pr2]
            if (r0 := rk[nm_pos[x[0]]]) is not None
            and (r1 := rk[nm_pos[x[1]]]) is not None
            and r0 == r1
        ]
        add("pair_name", pair_keep)
        add("number_pos", _number_pos_sets(names))
        add("range_gap", _runs_gap(rk, names))

    for j, so in enumerate(score_of):
        if so is None:
            continue
        cols = _score_of_columns(so, names)
        if cols:
            add("score_col", [cols], names[j])

    return pd.DataFrame(
        {
            "source": pd.Series(rows_source, dtype="string"),
            "info": pd.Series([pd.NA if v is None else v for v in rows_info], dtype="string"),
            "columns": pd.Series(rows_cols, dtype=object),
        }
    )


def _scale_candidates_pool(sets: pd.DataFrame, min_j: float = 0.8) -> pd.DataFrame:
    """Pool overlapping candidate column sets by Jaccard similarity (``.scale_candidates_pool()``)."""
    import numpy as np
    import pandas as pd

    if len(sets) == 0:
        data: dict[str, Any] = {"columns": pd.Series([], dtype=object)}
        for k in _SCALE_CANDIDATE_SOURCES:
            data[k] = pd.Series([], dtype="boolean")
        for k in ("kept", "dropped", "score_col"):
            data[f"info_{k}"] = pd.Series([], dtype="string")
        return pd.DataFrame(data)

    rank = {src: i for i, src in enumerate(_SCALE_CANDIDATE_SOURCES)}
    sources_raw = [as_str(s) or "" for s in sets["source"].tolist()]
    order = sorted(range(len(sets)), key=lambda i: rank.get(sources_raw[i], len(rank)))
    cols_raw = sets["columns"].tolist()
    ordered_cols = [list(cols_raw[i]) for i in order]
    ordered_src = [sources_raw[i] for i in order]
    ordered_info = [
        None if is_missing(sets["info"].iat[i]) else str(sets["info"].iat[i]) for i in order
    ]

    j_mat = _jaccard_matrix(ordered_cols)
    chosen: list[int] = []
    for i in range(len(ordered_cols)):
        if not chosen or float(j_mat[i, chosen].max()) < min_j:
            chosen.append(i)

    cands = [ordered_cols[i] for i in chosen]
    close = j_mat[:, chosen] >= min_j
    src_arr = np.array(ordered_src, dtype=object)

    out_data: dict[str, Any] = {"columns": pd.Series(cands, dtype=object)}
    for k in _SCALE_CANDIDATE_SOURCES:
        mask = close & (src_arr[:, None] == k)
        out_data[k] = pd.Series(mask.any(axis=0).tolist(), dtype="boolean")
    for k in ("kept", "dropped", "score_col"):
        info_vals: list[Any] = []
        for j in range(len(cands)):
            hits = np.flatnonzero((src_arr == k) & close[:, j])
            if hits.size > 0 and ordered_info[int(hits[0])] is not None:
                info_vals.append(ordered_info[int(hits[0])])
            else:
                info_vals.append(pd.NA)
        out_data[f"info_{k}"] = pd.Series(info_vals, dtype="string")
    return pd.DataFrame(out_data)


# -----------------------------------------------------------------------------
# Candidate properties, file features, waves, stored scores
# -----------------------------------------------------------------------------


def _waves_set(nm: str | Sequence[str]) -> bool:
    """Whether column names differ only in a measurement wave (``.waves_set()``)."""
    if isinstance(nm, str) or len(nm) < 2:
        return False

    def cp(seq: list[str]) -> str:
        n = min(len(s) for s in seq)
        i = 0
        while i < n and len({s[i] for s in seq}) == 1:
            i += 1
        return seq[0][:i]

    low = [str(s).lower() for s in nm]
    p = cp(low)
    sfx = cp([s[::-1] for s in low])[::-1]
    if len(p) + len(sfx) >= min(len(s) for s in low):
        return False
    end_trim = len(sfx)
    v = [s[len(p) : len(s) - end_trim] for s in low]
    tm = "(w|t|wave|time|tp|session|sess|day|visit|week|month|year|y|occasion)"
    p2 = re.sub(r"[^_.]*$", "", p)
    s2 = re.sub(r"^[^_.]*", "", sfx)
    s2_len = len(s2)
    v2 = [s[len(p2) : len(s) - s2_len] for s in low]
    by_prefix = bool(re.search(rf"(^|[_.]){tm}[_.]?$", p)) and all(
        bool(re.match(r"^[0-9]+$", x)) for x in v
    )
    by_word = all(
        bool(
            re.match(
                rf"^{tm}[_.]?[0-9]+$|^(pre|post|baseline|bl|fu|followup|follow_up)[0-9]*$",
                x,
            )
        )
        for x in v2
    )
    return by_prefix or by_word


def _numeric_matrix(df: pd.DataFrame) -> pd.DataFrame:
    """Convert a DataFrame's columns to numeric float64 (``.numeric_matrix()``)."""
    import pandas as pd

    from metacheck.datacheck.scale_reliability import _to_numeric_array

    cols = [str(c) for c in df.columns]
    if not cols:
        return pd.DataFrame(index=df.index)
    data = {i: _to_numeric_array(df.iloc[:, i]) for i in range(len(cols))}
    out = pd.DataFrame(data, index=df.index)
    out.columns = pd.Index(cols, dtype=object)
    return out


def _decimals_of(y: Any) -> int | None:
    """Fewest decimals (0..4) holding every non-NA value of *y*, else ``None`` (``.decimals_of()``)."""
    import numpy as np

    arr = np.asarray(y, dtype=np.float64)
    arr = arr[~np.isnan(arr)]
    if arr.size == 0:
        return None
    if not np.all(np.isfinite(arr)):
        return None
    for v in range(5):
        scaled = arr * (10**v)
        if bool(np.all(np.abs(scaled - np.round(scaled)) < 1e-6)):
            return v
    return None


def _stored_score_of(
    x: pd.DataFrame | np.ndarray[Any, Any],
    y: pd.DataFrame | None,
    dec: Sequence[int | None],
    items: Collection[str] = (),
) -> dict[str, str | None]:
    """Detect whether another column in *y* is the mean or sum of *x* (``.stored_score_of()``).

    *items* are the names of columns of *y* to leave out: those of *x* itself.
    """
    import numpy as np
    import pandas as pd

    out: dict[str, str | None] = {"exact": None, "rounded": None}
    x_arr = (
        x.to_numpy(dtype=np.float64)
        if isinstance(x, pd.DataFrame)
        else np.asarray(x, dtype=np.float64)
    )
    if x_arr.ndim != 2 or y is None or y.shape[1] == 0:
        return out
    ok = np.flatnonzero(~np.isnan(x_arr).any(axis=1))
    if ok.size < 20:
        return out
    xo = x_arr[ok]
    y_names = [str(c) for c in y.columns]
    y_arr = y.to_numpy(dtype=np.float64)
    other = np.array([c not in items for c in y_names], dtype=bool)
    versions: list[tuple[str, np.ndarray[Any, np.dtype[np.float64]]]] = [("stored", xo)]
    try:
        rev = _reversed_items(xo)
    except Exception:
        rev = np.zeros(0, dtype=bool)
    if rev.size and bool(rev.any()):
        fl = xo.copy()
        lo_hi = float(xo.min()) + float(xo.max())
        fl[:, rev] = lo_hi - fl[:, rev]
        versions.append(("reversed", fl))

    head = ok[:50]
    # A column that is the score may differ in at most 5% of the rows of `head`, so in one more row
    # than that (3 of 50) it agrees at least once: only the columns that do, within the widest
    # tolerance, are compared on `head` and on all rows. Comparing every column there for each
    # candidate set took most of the search's time in a wide table.
    few = head[: math.floor(head.size * 0.05 + 1e-9) + 1]
    y_few = y_arr[few]
    tol_r = np.array(
        [
            0.006
            if (d is None or is_missing(d) or int(d) == 0)
            else max(0.006, 0.5 * (10 ** -int(d)) + 1e-9)
            for d in dec
        ],
        dtype=np.float64,
    )
    tol_exact = np.full(y_arr.shape[1], 0.006, dtype=np.float64)

    for v_name, mat in versions:
        for how in ("mean", "sum"):
            t = mat.mean(axis=1) if how == "mean" else mat.sum(axis=1)
            near = np.abs(y_few - t[: few.size, None]) <= tol_r  # (False for a missing value)
            may = np.flatnonzero(near.any(axis=0) & other)
            if may.size == 0:
                continue
            diff_head = np.abs(y_arr[np.ix_(head, may)] - t[: head.size, None])
            for kind in ("exact", "rounded"):
                if out[kind] is not None:
                    continue
                tol = tol_exact if kind == "exact" else tol_r
                passed = may[(diff_head <= tol[may]).mean(axis=0) >= 0.95]
                for j in passed.tolist():
                    col_y = y_arr[ok, j]
                    k_mask = ~np.isnan(col_y)
                    if (
                        int(k_mask.sum()) >= 20
                        and float(np.mean(np.abs(col_y[k_mask] - t[k_mask]) <= tol[j])) >= 0.95
                    ):
                        rev_s = ", reversed" if v_name == "reversed" else ""
                        if kind == "rounded":
                            dec_j = dec[j]
                            dec_s = (
                                "NA" if (dec_j is None or is_missing(dec_j)) else str(int(dec_j))
                            )
                            rnd_s = f", {dec_s} decimals"
                        else:
                            rnd_s = ""
                        out[kind] = f"{y_names[j]} ({how}{rev_s}{rnd_s})"
                        break
    return out


#: The longest run of characters that is indexed as a name: a longer one is no name but compressed
#: JavaScript, or an image stored as text.
_CODE_NAME_MAX = 1000
#: What makes the text before or after a name in the code part of a longer name.
_AFTER_A_NAME = frozenset("abcdefghijklmnopqrstuvwxyz0123456789_")
_BEFORE_A_NAME = _AFTER_A_NAME | {"."}


def _code_name_index(lines: Sequence[str]) -> dict[str, Any]:
    """Index identifier runs in lowercased code *lines* for fast name lookup.

    Port of ``R/scale-candidates.R::.code_name_index()``: each run of letters, digits, ``_`` and
    ``.``, and each such run cut off before each of its full stops, up to :data:`_CODE_NAME_MAX`.
    """
    runs: set[str] = set()
    run_re = re.compile(r"[a-z0-9_.]+")
    for line in lines:
        if not line:
            continue
        for m in run_re.finditer(line):
            r = m.group(0)
            if len(r) <= _CODE_NAME_MAX:
                runs.add(r)
            pos = r.find(".", 1, _CODE_NAME_MAX + 1)
            while pos != -1:
                runs.add(r[:pos])
                pos = r.find(".", pos + 1, _CODE_NAME_MAX + 1)
    runs.discard("")
    return {"runs": runs, "asked": {}}


def _code_uses_name(x: str | None, index: dict[str, Any] | None, code_text: str) -> bool:
    """Whether *code_text* uses identifier *x* (lowercase), using *index* when possible.

    Port of ``R/scale-candidates.R::.code_uses_name()``.
    """

    def search(name: str) -> bool:
        at = code_text.find(name)
        while at != -1:
            end = at + len(name)
            if (
                code_text[max(at - 1, 0) : at] not in _BEFORE_A_NAME
                and code_text[end : end + 1] not in _AFTER_A_NAME
            ):
                return True
            at = code_text.find(name, at + 1)
        return False

    if not x:
        return False
    if index is None or len(x) > _CODE_NAME_MAX:
        return search(x)
    # a name with other characters ("theta_mu[1]") stands in the code only where the part before
    # the first of them stands there as a name of its own
    start = re.match(r"[a-z0-9_.]+", x)
    if start is not None and (start.group() == x or start.group() not in index["runs"]):
        return start.group() in index["runs"]
    key = f"name:{x}"
    asked: dict[str, bool] = index["asked"]
    if key not in asked:
        asked[key] = search(x)
    return asked[key]


def _scale_candidate_properties(
    cands: pd.DataFrame,
    columns: pd.DataFrame,
    labels: pd.DataFrame | None = None,
    df: pd.DataFrame | None = None,
    code_text: str = "",
    code_names: dict[str, Any] | None = None,
) -> pd.DataFrame:
    """Compute column, answer, and score properties for each candidate (``.scale_candidate_properties()``)."""
    import numpy as np
    import pandas as pd

    from metacheck.datacheck._checks_blocks import _scale_block_is_ratinglike

    if code_names is None and code_text:
        with contextlib.suppress(Exception):
            code_names = _code_name_index(code_text.split("\n"))

    nm = [str(c) for c in columns["column_name"].tolist()]
    n_nm = len(nm)
    nm_pos: dict[str, int] = {}
    for idx, c in enumerate(nm):
        nm_pos.setdefault(c, idx)
    src = (
        as_str(columns["source_file"].iat[0])
        if "source_file" in columns.columns and len(columns) > 0
        else None
    )

    roles = _col_as_chr(columns, "role", n_nm)
    mins_s = _col_as_chr(columns, "min", n_nm)
    maxs_s = _col_as_chr(columns, "max", n_nm)
    vl_s = _col_as_chr(labels, "value_labels", n_nm)
    aset_s = _col_as_chr(columns, "answer_set", n_nm)
    concept_s = _col_as_chr(columns, "concept", n_nm)
    lab_s = _col_as_chr(labels, "label", n_nm)
    rep_s = _col_as_chr(columns, "representation", n_nm)
    whole_s = _col_as_chr(columns, "whole", n_nm)

    def all_same(vals: Sequence[str | None]) -> bool:
        return bool(vals) and all(v is not None and v != "" for v in vals) and len(set(vals)) == 1

    y_df: pd.DataFrame | None = None
    dec: list[int | None] = []
    df_cols_set: set[str] = set()
    if df is not None:
        df_cols_set = {str(c) for c in df.columns}
        idc = {nm[i] for i in range(n_nm) if roles[i] == "identifier"}
        keep_cols = [c for c in df.columns if str(c) not in idc]
        y_all = _numeric_matrix(df[keep_cols])
        keep_idx: list[int] = []
        for j in range(y_all.shape[1]):
            col_arr = y_all.iloc[:, j].to_numpy(dtype=np.float64)
            valid = col_arr[~np.isnan(col_arr)]
            if valid.size >= 20 and float(np.std(valid, ddof=1)) > 0.0:
                keep_idx.append(j)
        y_df = y_all.iloc[:, keep_idx]
        dec = [
            _decimals_of(y_df.iloc[:, j].to_numpy(dtype=np.float64)) for j in range(y_df.shape[1])
        ]

    @functools.cache  # (a column is in many of the candidate sets)
    def in_code(name: str) -> bool:
        return _code_uses_name(name.lower(), code_names, code_text)

    records: list[dict[str, Any]] = []
    for raw_cols in cands["columns"].tolist():
        cols = [str(c) for c in raw_cols]
        p = [nm_pos[c] for c in cols]
        r: dict[str, Any] = {}
        r["contiguous"] = (max(p) - min(p) + 1) == len(p)
        tmpl = [str(sub(r"[0-9]+([^0-9]*)$", r"#\1", c)) for c in cols]
        nums = [as_int(sub(r"^.*?([0-9]+)[^0-9]*$", r"\1", c)) for c in cols]
        r["one_template"] = all("#" in t for t in tmpl) and len(set(tmpl)) == 1
        r["numbers_in_order"] = (
            r["one_template"]
            and all(v is not None for v in nums)
            and all(int(nums[i + 1]) - int(nums[i]) == 1 for i in range(len(nums) - 1))  # type: ignore[arg-type]
        )
        mn = [as_float(mins_s[i]) for i in p]
        mx = [as_float(maxs_s[i]) for i in p]
        r["same_range"] = all(
            lo is not None and hi is not None and math.isfinite(lo) and math.isfinite(hi)
            for lo, hi in zip(mn, mx, strict=True)
        ) and all_same(
            [f"{as_character(lo)} {as_character(hi)}" for lo, hi in zip(mn, mx, strict=True)]
        )
        r["same_value_labels"] = all_same([vl_s[i] for i in p])
        r["same_answer_set"] = all_same([aset_s[i] for i in p])
        r["share_likert"] = sum(1 for i in p if concept_s[i] == "likert") / len(p)
        r["share_labelled"] = sum(1 for i in p if lab_s[i] is not None and lab_s[i] != "") / len(p)
        r["share_in_code"] = sum(map(in_code, cols)) / len(cols) if code_text else math.nan
        r["rating_like"] = bool(_scale_block_is_ratinglike(cols, src, columns))
        nu_idx = [i for i in p if rep_s[i] == "numeric"]
        r["share_not_whole"] = (
            sum(1 for i in nu_idx if whole_s[i] == "FALSE") / len(nu_idx) if nu_idx else 0.0
        )
        r["waves"] = _waves_set(cols)
        r["n_complete"] = math.nan
        r["alpha"] = math.nan
        r["alpha_as_stored"] = math.nan
        r["mean_r"] = math.nan
        r["mean_r_pairwise"] = math.nan
        r["info_score_exact"] = None
        r["info_score_rounded"] = None
        if df is not None and all(c in df_cols_set for c in cols):
            x_mat = _numeric_matrix(df[cols])
            if y_df is not None:
                sc = _stored_score_of(x_mat, y_df, dec, items=set(cols))
                r["info_score_exact"] = sc["exact"]
                r["info_score_rounded"] = sc["rounded"]
            try:
                rel = _scale_reliability(df[cols], min_rows=10)
            except Exception:
                rel = None
            if rel is not None:
                r["n_complete"] = float(rel["n_complete"])
                r["alpha"] = float(rel["alpha"])
                r["alpha_as_stored"] = float(rel["alpha_as_stored"])
                r["mean_r"] = float(rel["mean_r"])
            corr_df = x_mat.corr()
            corr_mat = corr_df.to_numpy(dtype=np.float64)
            iu = np.triu_indices(corr_mat.shape[0], k=1)
            upper = corr_mat[iu]
            valid_u = upper[~np.isnan(upper)]
            r["mean_r_pairwise"] = float(valid_u.mean()) if valid_u.size > 0 else math.nan
        r["score_exact"] = r["info_score_exact"] is not None
        r["score_rounded"] = r["info_score_rounded"] is not None
        records.append(r)

    bool_cols = (
        "contiguous",
        "one_template",
        "numbers_in_order",
        "same_range",
        "same_value_labels",
        "same_answer_set",
        "rating_like",
        "waves",
        "score_exact",
        "score_rounded",
    )
    float_cols = (
        "share_likert",
        "share_labelled",
        "share_in_code",
        "share_not_whole",
        "n_complete",
        "alpha",
        "alpha_as_stored",
        "mean_r",
        "mean_r_pairwise",
    )
    str_cols = ("info_score_exact", "info_score_rounded")
    col_order = (
        "contiguous",
        "one_template",
        "numbers_in_order",
        "same_range",
        "same_value_labels",
        "same_answer_set",
        "share_likert",
        "share_labelled",
        "share_in_code",
        "rating_like",
        "share_not_whole",
        "waves",
        "n_complete",
        "alpha",
        "alpha_as_stored",
        "mean_r",
        "mean_r_pairwise",
        "info_score_exact",
        "info_score_rounded",
        "score_exact",
        "score_rounded",
    )
    prop_data: dict[str, Any] = {}
    for col in col_order:
        vals = [rec[col] for rec in records]
        if col in bool_cols:
            prop_data[col] = pd.Series(vals, dtype="boolean")
        elif col in float_cols:
            prop_data[col] = pd.Series(vals, dtype="float64")
        elif col in str_cols:
            prop_data[col] = pd.Series([pd.NA if v is None else v for v in vals], dtype="string")
    props_df = pd.DataFrame(prop_data)
    return pd.concat([cands.reset_index(drop=True), props_df], axis=1)


def _scale_file_features(
    columns: pd.DataFrame,
    paper_text: str | Sequence[str] = "",
    files: Sequence[str] = (),
    deposit: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """File- and deposit-level features for scale detection (``.scale_file_features()``).

    *deposit*: what the text and the files say, where the caller has it already
    (:func:`_scale_deposit_features`).
    """
    n_rows = len(columns)
    mn = [as_float(v) for v in _col_as_chr(columns, "min", n_rows)]
    mx = [as_float(v) for v in _col_as_chr(columns, "max", n_rows)]
    nu = [as_float(v) for v in _col_as_chr(columns, "n_unique", n_rows)]
    rating = [
        lo is not None
        and hi is not None
        and n_u is not None
        and math.isfinite(lo)
        and math.isfinite(hi)
        and math.isfinite(n_u)
        and lo >= -3.0
        and hi <= 11.0
        and 2.0 <= n_u <= 11.0
        for lo, hi, n_u in zip(mn, mx, nu, strict=True)
    ]
    if deposit is None:
        deposit = _scale_deposit_features(paper_text, files)
    rating_share = float(r_round(sum(rating) / len(rating), 3)) if rating else 0.0
    return {"rating_share": rating_share, **deposit}


def _scale_deposit_features(
    paper_text: str | Sequence[str] = "", files: Sequence[str] = ()
) -> dict[str, Any]:
    """The features of :func:`_scale_file_features` that every data file of a deposit shares
    (``.scale_deposit_features()``): asked once per paper, as a deposit can have thousands of
    data files."""
    if isinstance(paper_text, str):
        txt = paper_text.lower()
    else:
        txt = " ".join(str(x) for x in paper_text if not is_missing(x)).lower()
    hits = len(
        regextract_all(
            r"\b(scales?|subscales?|likert|questionnaires?|inventory|cronbach|alpha)\b",
            txt,
        )
    )
    basenames = [os.path.basename(str(f).replace("\\", "/")).lower() for f in files]
    docs = any(
        _file_ext(b) in ("pdf", "docx", "txt", "md")
        and bool(grepl(_SCALE_DOC_RE, b))
        and "paper_text" not in b
        for b in basenames
    )
    return {"paper_scales": hits >= 3, "docs": docs}


#: The columns of data_check's table that say which file a column is in (``.scale_own_file_cols``):
#: they differ between two copies of a table, and change nothing about its scales
_SCALE_OWN_FILE_COLS = ("paper_id", "repo_url", "source_file", "sheet", "group")


class _ScaleProperties:
    """:func:`_scale_candidate_properties`, worked out once for the copies of a table.

    A deposit can hold the same data in each of its repositories. R compares the tables by their
    digest; here two tables are compared only when their candidates and sizes are the same.
    """

    def __init__(self) -> None:
        self.known: dict[Any, list[tuple[list[Any], pd.DataFrame]]] = {}

    def of(
        self,
        pid: str | None,
        cands: pd.DataFrame,
        columns: pd.DataFrame,
        cb: pd.DataFrame | None,
        preview: pd.DataFrame,
        code_text: str,
        code_names: dict[str, Any] | None,
    ) -> pd.DataFrame:
        import pandas as pd

        shape = None if preview is None else preview.shape
        key = (pid, shape, tuple(tuple(c) for c in cands["columns"]))
        table = [
            columns.drop(columns=[c for c in _SCALE_OWN_FILE_COLS if c in columns.columns]),
            None if cb is None else cb[[c for c in ("label", "value_labels") if c in cb.columns]],
            preview,
        ]
        for other, found in self.known.get(key, ()):
            if all(
                a is b or (a is not None and b is not None and a.equals(b))
                for a, b in zip(table, other, strict=True)
            ):
                return pd.concat([cands.reset_index(drop=True), found], axis=1)
        out = _scale_candidate_properties(cands, columns, cb, preview, code_text, code_names)
        self.known.setdefault(key, []).append((table, out.iloc[:, cands.shape[1] :]))
        return out


# -----------------------------------------------------------------------------
# Decision rule signals, probability and non-overlapping selection
# -----------------------------------------------------------------------------


def _scale_rule_signals(cands: pd.DataFrame, features: Mapping[str, Any]) -> pd.DataFrame:
    """Yes/no signals (0/1 floats) for each candidate (``.scale_rule_signals()``)."""
    import pandas as pd

    n = len(cands)

    def _first_col(col: str) -> pd.Series[Any]:
        s = cands[col]
        return s.iloc[:, 0] if isinstance(s, pd.DataFrame) else s

    def yes_bool(col: str) -> list[float]:
        if col not in cands.columns:
            return [0.0] * n
        return [1.0 if (not is_missing(v) and bool(v)) else 0.0 for v in _first_col(col).tolist()]

    def yes_ge(col: str, thr: float) -> list[float]:
        if col not in cands.columns:
            return [0.0] * n
        out: list[float] = []
        for v in _first_col(col).tolist():
            f = as_float(v)
            out.append(1.0 if (f is not None and not math.isnan(f) and f >= thr) else 0.0)
        return out

    data: dict[str, Any] = {}
    for k in (*_SCALE_CANDIDATE_SOURCES, "score_exact"):
        data[k] = yes_bool(k)
    # a reliability analysis or factor model stored in a JASP or jamovi file is
    # the same evidence as one written in a script: one signal each
    data["script_reliability"] = [
        max(a, b)
        for a, b in zip(data["script_reliability"], data["analysis_reliability"], strict=True)
    ]
    data["script_measurement"] = [
        max(a, b)
        for a, b in zip(data["script_measurement"], data["analysis_measurement"], strict=True)
    ]
    del data["analysis_reliability"]
    del data["analysis_measurement"]
    data["rating_like"] = yes_bool("rating_like")
    data["complete10"] = yes_ge("n_complete", 10.0)
    data["alpha_6"] = yes_ge("alpha", 0.6)
    data["alpha_stored_6"] = yes_ge("alpha_as_stored", 0.6)
    data["pair_r_2"] = yes_ge("mean_r_pairwise", 0.2)
    data["contiguous"] = yes_bool("contiguous")
    data["one_template"] = yes_bool("one_template")
    data["numbers_in_order"] = yes_bool("numbers_in_order")
    data["same_range_prop"] = yes_bool("same_range")
    data["same_value_labels"] = yes_bool("same_value_labels")
    data["same_answer_set"] = yes_bool("same_answer_set")
    data["likert"] = yes_ge("share_likert", 0.8)
    data["labelled"] = yes_ge("share_labelled", 0.8)
    data["in_code"] = yes_ge("share_in_code", 0.8)
    data["three_plus"] = [1.0 if len(c) >= 3 else 0.0 for c in cands["columns"].tolist()]
    data["not_whole"] = yes_ge("share_not_whole", 0.5)
    data["waves"] = yes_bool("waves")

    rs_raw = features.get("rating_share") if features is not None else None
    rs = 0.0 if (rs_raw is None or is_missing(rs_raw)) else float(rs_raw)
    ps = 1.0 if (features is not None and is_true(features.get("paper_scales"))) else 0.0
    dc = 1.0 if (features is not None and is_true(features.get("docs"))) else 0.0
    data["file_rating_share"] = [rs] * n
    data["paper_scales"] = [ps] * n
    data["docs"] = [dc] * n
    for k in _SCALE_WEAK_SOURCES:
        data[f"file_rating_share:{k}"] = [rs * v for v in data[k]]
    return pd.DataFrame({k: pd.Series(v, dtype="float64") for k, v in data.items()})


def _scale_rule_probability(
    signals: pd.DataFrame,
    weights: Mapping[str, float | None] = _SCALE_RULE_WEIGHTS,
) -> np.ndarray[Any, np.dtype[np.float64]]:
    """Logistic-regression probability that each candidate is a scale (``.scale_rule_probability()``)."""
    import numpy as np

    w = {k: float(v) for k, v in weights.items() if v is not None and not is_missing(v)}
    lp = np.full(len(signals), w.get("(Intercept)", 0.0), dtype=np.float64)
    for k, wv in w.items():
        if k in signals.columns:
            lp = lp + wv * signals[k].to_numpy(dtype=np.float64)
    # Numerically stable logistic function (stats::plogis)
    pos = lp >= 0.0
    out = np.empty_like(lp, dtype=np.float64)
    out[pos] = 1.0 / (1.0 + np.exp(-lp[pos]))
    exp_lp = np.exp(lp[~pos])
    out[~pos] = exp_lp / (1.0 + exp_lp)
    return out


def _scale_candidates_select(
    cands: pd.DataFrame,
    p: Sequence[float | None] | np.ndarray[Any, Any],
    threshold: float = 0.3,
    max_overlap: float = 0.2,
    max_r: float = 0.98,
) -> list[bool]:
    """Select non-overlapping likely scale candidates (``.scale_candidates_select()``)."""
    n = len(cands)
    keep = [False] * n
    p_vals = [as_float(v) for v in p]
    if "mean_r" in cands.columns:
        mr_series: Any = cands["mean_r"]
        if hasattr(mr_series, "iloc") and getattr(mr_series, "ndim", 1) == 2:
            mr_series = mr_series.iloc[:, 0]
        copies = [
            (mr is not None and not math.isnan(mr) and mr > max_r)
            for mr in (as_float(v) for v in mr_series.tolist())
        ]
    else:
        copies = [False] * n
    eligible = [
        j
        for j, pj in enumerate(p_vals)
        if pj is not None and not math.isnan(pj) and pj >= threshold and not copies[j]
    ]
    cols_list = [list(c) for c in cands["columns"].tolist()]
    eligible.sort(key=lambda j: (-float(p_vals[j]), -len(cols_list[j])))  # type: ignore[arg-type]
    taken: set[str] = set()
    for j in eligible:
        cl = cols_list[j]
        if cl and (sum(1 for c in cl if c in taken) / len(cl)) > max_overlap:
            continue
        keep[j] = True
        taken.update(cl)
    return keep


# -----------------------------------------------------------------------------
# End-to-end rule selection & unassigned rating columns
# -----------------------------------------------------------------------------


def _empty_groups_base() -> pd.DataFrame:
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


def _empty_dropped_groups() -> pd.DataFrame:
    import pandas as pd

    return pd.DataFrame(
        {
            "source_file": pd.Series([], dtype="string"),
            "prefix": pd.Series([], dtype="string"),
            "scale": pd.Series([], dtype="string"),
            "columns": pd.Series([], dtype=object),
            "n_complete": pd.Series([], dtype="Int64"),
            "alpha": pd.Series([], dtype="float64"),
            "reason": pd.Series([], dtype="string"),
        }
    )


def _gkey_row(source_file: Any, cols: Sequence[Any]) -> str:
    sf = "" if is_missing(source_file) else str(source_file)
    sorted_cols = "\x01".join(sorted((str(c) for c in cols), key=r_sort_key))
    return f"{sf}\x02{sorted_cols}"


def _scale_groups_by_rule(
    groups: pd.DataFrame | None,
    kept: pd.DataFrame | None,
    previews: Mapping[str, pd.DataFrame] | None,
    columns_df: pd.DataFrame | None,
    labels_df: pd.DataFrame | None = None,
    structure_df: pd.DataFrame | None = None,
    paper: Any = None,
    threshold: float = 0.3,
    max_overlap: float = 0.2,
    weights: Mapping[str, float | None] = _SCALE_RULE_WEIGHTS,
) -> pd.DataFrame:
    """Choose the scales of each data file using the logistic selection rule.

    Port of ``R/scale-candidates.R::.scale_groups_by_rule()``. Never mutates
    its inputs; attaches ``attrs["dropped"]`` listing groups not chosen.
    """
    import pandas as pd

    from metacheck.codecheck.core import code_read
    from metacheck.modules._codebook import _scale_is_nonanalytic_col
    from metacheck.papers.model import PaperList, is_paper

    base = _empty_groups_base()
    base_cols = list(base.columns)
    if groups is None:
        grp = base.copy()
    else:
        grp = groups.copy().reset_index(drop=True)
        if "evidence" not in grp.columns:
            grp["evidence"] = pd.Series([[] for _ in range(len(grp))], dtype=object)

    grp_keys = [
        _gkey_row(sf, cols)
        for sf, cols in zip(grp["source_file"].tolist(), grp["columns"].tolist(), strict=True)
    ]
    kept_key_set: set[str] = set()
    if kept is not None and len(kept) > 0:
        kept_key_set = {
            _gkey_row(sf, cols)
            for sf, cols in zip(kept["source_file"].tolist(), kept["columns"].tolist(), strict=True)
        }
    was_kept = [k in kept_key_set for k in grp_keys]
    dropped_in: pd.DataFrame | None = kept.attrs.get("dropped") if kept is not None else None

    sdf = structure_df if isinstance(structure_df, pd.DataFrame) else pd.DataFrame()
    cdf = columns_df if isinstance(columns_df, pd.DataFrame) else pd.DataFrame()
    ldf = labels_df if isinstance(labels_df, pd.DataFrame) else pd.DataFrame()

    n_sdf = len(sdf)
    s_pid = _col_as_chr(sdf, "paper_id", n_sdf)
    s_loc = _col_as_chr(sdf, "file_location", n_sdf)
    s_dtype = _col_as_chr(sdf, "data_type", n_sdf)
    s_fname = _col_as_chr(sdf, "file_name", n_sdf)

    n_cdf = len(cdf)
    c_file = _col_as_chr(cdf, "source_file", n_cdf)
    c_pid = _col_as_chr(cdf, "paper_id", n_cdf) if "paper_id" in cdf.columns else [None] * n_cdf
    pid_by_file: dict[str, str | None] = {}
    for sf, pid in zip(c_file, c_pid, strict=True):
        if sf is not None:
            pid_by_file.setdefault(sf, pid)

    n_ldf = len(ldf)
    l_file = _col_as_chr(ldf, "source_file", n_ldf)
    l_col = _col_as_chr(ldf, "column_name", n_ldf)
    l_scale = _col_as_chr(ldf, "scale", n_ldf)
    l_conf = _col_as_chr(ldf, "scale_confidence", n_ldf)
    l_src = _col_as_chr(ldf, "scale_source", n_ldf)
    l_index: dict[tuple[str | None, str | None], int] = {}
    for i, (sf, cn) in enumerate(zip(l_file, l_col, strict=True)):
        l_index.setdefault((sf, cn), i)

    paper_parts: dict[str, dict[str, Any]] = {}

    def parts_of(pid: str | None) -> dict[str, Any]:
        key = "(no paper id)" if pid is None else pid
        if key in paper_parts:
            return paper_parts[key]
        mine = [i for i in range(n_sdf) if pid is None or s_pid[i] is None or s_pid[i] == pid]
        code: list[str] = []
        omv: list[str] = []
        jasp: list[str] = []
        fnames: list[str] = []
        for i in mine:
            if s_fname[i] is not None:
                fnames.append(s_fname[i])  # type: ignore[arg-type]
            loc = s_loc[i]
            if loc is None or not os.path.exists(loc):
                continue
            if s_dtype[i] == "code":
                code.append(loc)
            ext_loc = _file_ext(loc).lower()
            if ext_loc == "omv":
                omv.append(loc)
            elif ext_loc == "jasp":
                jasp.append(loc)
        code_chunks: list[str] = []
        if code:
            dups = _same_file_before(code)
            uniq_code = [p_path for p_path, d in zip(code, dups, strict=True) if not d][:100]
            for p_path in uniq_code:
                with contextlib.suppress(Exception):
                    if os.path.getsize(p_path) < 2_000_000:
                        code_chunks.extend(code_read(p_path))
        code_lines = [line.lower() for line in code_chunks]
        code_text = "\n".join(code_lines) if code_lines else ""
        code_names: dict[str, Any] | None = None
        if code_text:
            with contextlib.suppress(Exception):
                code_names = _code_name_index(code_lines)

        p_obj: Any = None
        if is_paper(paper):
            p_obj = paper
        elif isinstance(paper, PaperList) and pid is not None and pid in paper:
            p_obj = paper[pid]
        txt: list[str] | str = ""
        if is_paper(p_obj):
            p_text = getattr(p_obj, "text", None)
            if isinstance(p_text, pd.DataFrame) and len(p_text) > 0 and "text" in p_text.columns:
                txt = [str(v) for v in p_text["text"].tolist() if not is_missing(v)]

        try:
            st = _code_score_statements(code)
        except Exception:
            st = None
        paper_parts[key] = {
            "code": code,
            "statements": st,
            "omv": omv,
            "jasp": jasp,
            "code_text": code_text,
            "code_names": code_names,
            "features": _scale_deposit_features(txt, fnames),
        }
        return paper_parts[key]

    previews_map = previews or {}
    cdf_files_set = {sf for sf in c_file if sf is not None}
    files = [f for f in previews_map if f in cdf_files_set]
    files_set = set(files)

    properties = _ScaleProperties()
    out_rows: list[dict[str, Any]] = []
    carried = [False] * len(grp)
    grp_files = _col_as_chr(grp, "source_file", len(grp))
    grp_cols_list = [list(c) for c in grp["columns"].tolist()] if len(grp) > 0 else []

    for f in files:
        d_mask = [sf == f for sf in c_file]
        d = cdf.loc[d_mask].drop_duplicates(subset=["column_name"]).reset_index(drop=True)
        df_f = previews_map[f]
        if df_f is not None and df_f.shape[1] > 0:
            para_mask = _scale_is_nonanalytic_col(df_f)
            para = {str(c) for c, m in zip(df_f.columns, para_mask, strict=True) if m}
            if para:
                d = d.loc[~d["column_name"].isin(para)].reset_index(drop=True)
        nm = [str(c) for c in d["column_name"].tolist()]
        if len(nm) < 2:
            continue

        cb_rows = [l_index.get((f, c)) for c in nm]
        if len(ldf) > 0:
            cb = ldf.reindex([-1 if r is None else r for r in cb_rows]).reset_index(drop=True)
            missing_cb = pd.Series([r is None for r in cb_rows], index=cb.index)
            if missing_cb.any():
                for col_name in cb.columns:
                    cb.loc[missing_cb, col_name] = pd.NA
        else:
            cb = None

        pid = as_str(d["paper_id"].iat[0]) if "paper_id" in d.columns and len(d) > 0 else None
        pp = parts_of(pid)

        gi = [g for g, gf in enumerate(grp_files) if gf == f]
        gk = [g for g in gi if was_kept[g]]
        gd = [g for g in gi if not was_kept[g]]
        other: list[list[str]] = []
        for g in range(len(grp)):
            if not was_kept[g] or grp_files[g] == f:
                continue
            if pid is not None and "paper_id" in cdf.columns:
                g_pid = pid_by_file.get(grp_files[g] or "")
                if g_pid is not None and g_pid != pid:
                    continue
            other.append(grp_cols_list[g])

        sets = _scale_candidate_sets(
            nm,
            d,
            cb,
            kept={str(g): grp_cols_list[g] for g in gk},
            dropped={str(g): grp_cols_list[g] for g in gd},
            other=other,
            code_statements=pp["statements"],
            omv_files=pp["omv"],
            jasp_files=pp["jasp"],
        )
        if len(sets) == 0:
            continue
        cands = _scale_candidates_pool(sets)
        cands = properties.of(pid, cands, d, cb, df_f, pp["code_text"], pp["code_names"])
        feats = _scale_file_features(d, deposit=pp["features"])
        p_probs = _scale_rule_probability(_scale_rule_signals(cands, feats), weights)
        keep_mask = _scale_candidates_select(cands, p_probs, threshold, max_overlap)
        srcs = [k for k in _SCALE_CANDIDATE_SOURCES if k in cands.columns]
        src_series = {
            k: (s.iloc[:, 0] if isinstance(s, pd.DataFrame) else s)
            for k in srcs
            for s in (cands[k],)
        }

        cands_cols = cands["columns"].tolist()
        for j in range(len(cands)):
            if not keep_mask[j]:
                continue
            cols = [str(c) for c in cands_cols[j]]
            g_idx: int | None = None
            for info_col in ("info_kept", "info_dropped"):
                val = cands[info_col].iat[j]
                parsed = as_int(val)
                if parsed is not None:
                    g_idx = parsed
                    break
            if g_idx is not None:
                row_d: dict[str, Any] = {col: grp[col].iat[g_idx] for col in grp.columns}
                carried[g_idx] = True
            else:
                row_d = dict.fromkeys(base_cols, None)
                row_d["source_file"] = f
                row_d["evidence"] = []
                row_d["totals_only"] = False
                pre = _common_start(cols)
                row_d["prefix"] = pre if pre else cols[0]
                sc_vals = [
                    l_scale[idx] if (idx := l_index.get((f, c))) is not None else None for c in cols
                ]
                named = [s for s in sc_vals if s is not None and s != ""]
                if len(set(named)) == 1 and len(named) >= len(cols) / 2:
                    first_col = next(c for c, s in zip(cols, sc_vals, strict=True) if s == named[0])
                    li = l_index[(f, first_col)]
                    row_d["scale"] = named[0]
                    row_d["confidence"] = l_conf[li]
                    row_d["scale_source"] = l_src[li]
            row_d["columns"] = cols
            row_d["n_columns"] = len(cols)
            row_d["rule_p"] = float(r_round(float(p_probs[j]), 3))
            row_d["rule_sources"] = ", ".join(
                k
                for k in srcs
                if not is_missing(src_series[k].iat[j]) and bool(src_series[k].iat[j])
            )
            out_rows.append(row_d)

    all_names = _unique_preserve([*base_cols, *(k for rd in out_rows for k in rd)])
    if not out_rows:
        res = base.copy()
        res["rule_p"] = pd.Series([], dtype="float64")
        res["rule_sources"] = pd.Series([], dtype="string")
    else:
        res_data: dict[str, Any] = {}
        str_names = {"source_file", "prefix", "scale", "confidence", "scale_source", "rule_sources"}
        for col in all_names:
            vals = [rd.get(col) for rd in out_rows]
            if col in ("columns", "evidence"):
                res_data[col] = pd.Series(vals, dtype=object)
            elif col in str_names:
                res_data[col] = pd.Series(
                    [pd.NA if is_missing(v) else str(v) for v in vals], dtype="string"
                )
            elif col in ("n_columns", "max_item"):
                res_data[col] = pd.Series(
                    [pd.NA if is_missing(v) else as_int(v) for v in vals], dtype="Int64"
                )
            elif col == "totals_only":
                res_data[col] = pd.Series(
                    [pd.NA if is_missing(v) else bool(v) for v in vals], dtype="boolean"
                )
            elif col == "rule_p":
                float_vals: list[float] = [
                    math.nan if v is None or is_missing(v) else float(v) for v in vals
                ]
                res_data[col] = pd.Series(float_vals, dtype="float64")
            else:
                res_data[col] = pd.Series(vals, dtype=object)
        res = pd.DataFrame(res_data)

    # Groups not chosen
    none_dr = _empty_dropped_groups()
    dr_cols = list(none_dr.columns)
    old_map: dict[str, int] = {}
    if dropped_in is not None and len(dropped_in) > 0:
        for idx, (sf_d, cols_d) in enumerate(
            zip(dropped_in["source_file"].tolist(), dropped_in["columns"].tolist(), strict=True)
        ):
            k = _gkey_row(sf_d, cols_d)
            old_map.setdefault(k, idx)

    dr_rows: list[dict[str, Any]] = []
    for g in range(len(grp)):
        if carried[g] or grp_files[g] not in files_set:
            continue
        oi = old_map.get(grp_keys[g])
        if oi is not None and dropped_in is not None:
            dr_rows.append({c: dropped_in[c].iat[oi] for c in dr_cols})
        else:
            dr_rows.append(
                {
                    "source_file": grp["source_file"].iat[g],
                    "prefix": grp["prefix"].iat[g],
                    "scale": grp["scale"].iat[g],
                    "columns": list(grp_cols_list[g]),
                    "n_complete": pd.NA,
                    "alpha": math.nan,
                    "reason": "selection rule",
                }
            )
    if dropped_in is not None and len(dropped_in) > 0:
        for idx in range(len(dropped_in)):
            sf = as_str(dropped_in["source_file"].iat[idx])
            if sf not in files_set:
                dr_rows.append({c: dropped_in[c].iat[idx] for c in dr_cols})

    if dr_rows:
        dr = pd.DataFrame(
            {
                "source_file": pd.Series(
                    [
                        pd.NA if is_missing(r["source_file"]) else str(r["source_file"])
                        for r in dr_rows
                    ],
                    dtype="string",
                ),
                "prefix": pd.Series(
                    [pd.NA if is_missing(r["prefix"]) else str(r["prefix"]) for r in dr_rows],
                    dtype="string",
                ),
                "scale": pd.Series(
                    [pd.NA if is_missing(r["scale"]) else str(r["scale"]) for r in dr_rows],
                    dtype="string",
                ),
                "columns": pd.Series([list(r["columns"]) for r in dr_rows], dtype=object),
                "n_complete": pd.Series(
                    [
                        pd.NA if is_missing(r["n_complete"]) else as_int(r["n_complete"])
                        for r in dr_rows
                    ],
                    dtype="Int64",
                ),
                "alpha": pd.Series(
                    [math.nan if is_missing(r["alpha"]) else float(r["alpha"]) for r in dr_rows],
                    dtype="float64",
                ),
                "reason": pd.Series(
                    [pd.NA if is_missing(r["reason"]) else str(r["reason"]) for r in dr_rows],
                    dtype="string",
                ),
            }
        )
    else:
        dr = none_dr

    # Groups of files the rule did not see keep what the filter said
    if kept is not None and len(kept) > 0:
        unseen_mask = [as_str(sf) not in files_set for sf in kept["source_file"].tolist()]
        if any(unseen_mask):
            kept_unseen = kept.loc[unseen_mask].copy().reset_index(drop=True)
            for col in res.columns:
                if col not in kept_unseen.columns:
                    kept_unseen[col] = pd.NA
            res = pd.concat([res, kept_unseen[list(res.columns)]], ignore_index=True)

    res.attrs["dropped"] = dr
    return res


def _scale_unassigned_items(
    scale_groups: pd.DataFrame | None,
    columns_df: pd.DataFrame | None,
    min_cols: int = 5,
    labels_df: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Find rating columns (``concept == "likert"``) in no chosen scale.

    Port of ``R/scale-candidates.R::.scale_unassigned_items()``.
    """
    import pandas as pd

    none = pd.DataFrame(
        {
            "source_file": pd.Series([], dtype="string"),
            "n": pd.Series([], dtype="Int64"),
            "columns": pd.Series([], dtype=object),
        }
    )
    if (
        columns_df is None
        or len(columns_df) == 0
        or not all(k in columns_df.columns for k in ("source_file", "column_name", "concept"))
    ):
        return none

    n_cdf = len(columns_df)
    c_file = _col_as_chr(columns_df, "source_file", n_cdf)
    c_col = _col_as_chr(columns_df, "column_name", n_cdf)
    c_concept = _col_as_chr(columns_df, "concept", n_cdf)
    c_role = _col_as_chr(columns_df, "role", n_cdf)
    c_copy = _col_as_chr(columns_df, "copy_of", n_cdf)
    c_score = _col_as_chr(columns_df, "score_of", n_cdf)

    in_scale: set[tuple[str | None, str | None]] = set()
    if scale_groups is not None and len(scale_groups) > 0:
        for sf, cols in zip(
            _col_as_chr(scale_groups, "source_file", len(scale_groups)),
            scale_groups["columns"].tolist(),
            strict=True,
        ):
            for c in cols:
                in_scale.add((sf, str(c)))

    machinery: set[tuple[str | None, str | None]] = set()
    if (
        labels_df is not None
        and len(labels_df) > 0
        and all(k in labels_df.columns for k in ("source_file", "column_name", "label_method"))
    ):
        for sf, cn, lm in zip(
            _col_as_chr(labels_df, "source_file", len(labels_df)),
            _col_as_chr(labels_df, "column_name", len(labels_df)),
            _col_as_chr(labels_df, "label_method", len(labels_df)),
            strict=True,
        ):
            if lm == "paradata_rule":
                machinery.add((sf, cn))

    free_by_file: dict[str, list[str]] = {}
    file_order: list[str] = []
    for i in range(n_cdf):
        is_item = (
            c_concept[i] == "likert"
            and c_role[i] != "identifier"
            and c_copy[i] is None
            and c_score[i] is None
        )
        key = (c_file[i], c_col[i])
        if not is_item or key in in_scale or key in machinery:
            continue
        sf = c_file[i]
        cn = c_col[i]
        if sf is None or cn is None:
            continue
        if sf not in free_by_file:
            file_order.append(sf)
            free_by_file[sf] = []
        if cn not in free_by_file[sf]:
            free_by_file[sf].append(cn)

    out_files: list[str] = []
    out_n: list[int] = []
    out_cols: list[list[str]] = []
    for sf in file_order:
        cols = free_by_file[sf]
        if len(cols) < min_cols:
            continue
        out_files.append(sf)
        out_n.append(len(cols))
        out_cols.append(cols)
    if not out_files:
        return none
    return pd.DataFrame(
        {
            "source_file": pd.Series(out_files, dtype="string"),
            "n": pd.Series(out_n, dtype="Int64"),
            "columns": pd.Series(out_cols, dtype=object),
        }
    )


def _scale_set_is_scores(cols: Sequence[Any], df: pd.DataFrame | None) -> bool:
    """Whether a set of columns looks like subscale/scale scores rather than items (#850).

    Port of ``R/scale-candidates.R::.scale_set_is_scores()``.
    """
    import numpy as np
    import pandas as pd

    from metacheck.datacheck.scale_reliability import _to_numeric_array
    from metacheck.modules._codebook import _col_looks_like_total

    if df is None:
        return False
    df_names = {str(c) for c in df.columns}
    present = [str(c) for c in cols if not is_missing(c) and str(c) in df_names]
    if not present:
        return False
    totals: list[bool] = []
    for col in present:
        s: Any = df[col]
        if hasattr(s, "iloc") and getattr(s, "ndim", 1) == 2:
            s = s.iloc[:, 0]
        if isinstance(s.dtype, pd.CategoricalDtype):
            s = s.astype(object)
        arr = _to_numeric_array(s)
        v = arr[np.isfinite(arr)]
        if v.size == 0:
            continue
        is_tot = _col_looks_like_total(
            {"rng": float(v.max() - v.min()), "int": bool(np.all(v == np.round(v)))}
        )
        if is_tot is not None:
            totals.append(bool(is_tot))
    if not totals:
        return False
    return (sum(totals) / len(totals)) > 0.5


def _scale_groups_mark_totals(
    groups: pd.DataFrame | None,
    previews: Mapping[str, pd.DataFrame] | None,
) -> pd.DataFrame | None:
    """Mark chosen scale sets that are sets of scores as ``totals_only = True`` (#850).

    Port of ``R/scale-candidates.R::.scale_groups_mark_totals()``.
    """
    import pandas as pd

    if groups is None or len(groups) == 0:
        return groups
    out = groups.copy()
    prev_map = previews or {}
    if "totals_only" in out.columns:
        tot_vals = [bool(v) if not is_missing(v) else False for v in out["totals_only"].tolist()]
    else:
        tot_vals = [False] * len(out)
    sfiles = _col_as_chr(out, "source_file", len(out))
    col_lists = out["columns"].tolist()
    for i in range(len(out)):
        if tot_vals[i]:
            continue
        sf = sfiles[i]
        tot_vals[i] = _scale_set_is_scores(
            col_lists[i], prev_map.get(sf) if sf is not None else None
        )
    out["totals_only"] = pd.Series(tot_vals, dtype="boolean", index=out.index)
    return out
