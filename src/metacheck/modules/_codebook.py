"""Helpers of the codebook_check module (port of ``inst/modules/codebook_check.R``).

Everything after ``codebook_check()`` itself in the R module file lives here:
the report tabset, the three optional LLM tiers (unstructured codebook
parsing, fuzzy column matching / label merging, scale naming), the rules-only
scale and task matchers against the ``scales`` / ``tasks`` dictionaries, the
prefix-group scale pipeline (shared stems, loop collapse, item / derived
split), the paradata ("export machinery") filter and the OpenScales OSD
export.

Representations: ``previews`` is a ``dict`` file name -> data frame (R's named
list; a data frame may carry duplicated column names, as R's does);
``scale_groups`` is a data frame with a ``columns`` list column; an OSD object
is an :class:`OsdDefinition` (a ``dict`` whose ``attrs`` hold R's attributes).
LLM calls go through :func:`_llm`, a hook tests replace.
"""

from __future__ import annotations

import functools
import math
import re
import statistics
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, TypeGuard, cast, overload

import pandas as pd

from metacheck._r import grepl, gsub, r_round, r_sort_key, strsplit, sub, trimws
from metacheck._r.base import as_character, plural
from metacheck._values import as_float, is_true
from metacheck.datacheck._checks_blocks import _scale_number_groups
from metacheck.datacheck._kinds import as_text

__all__ = [
    "OsdDefinition",
    "codebook_file_tabset",
    "codebook_identify_scales",
    "codebook_match_llm",
    "codebook_parse_llm",
]

#: ``.scale_min_items`` (R/data_check_helpers.R)
_SCALE_MIN_ITEMS = 3
#: ``.scale_group_min_chars``
_SCALE_GROUP_MIN_CHARS = 3


# -----------------------------------------------------------------------------
# small R-semantics helpers
# -----------------------------------------------------------------------------


def _na(x: Any) -> bool:
    if x is None:
        return True
    if isinstance(x, str):
        return False
    if isinstance(x, float):
        return math.isnan(x)
    if x is pd.NA or x is pd.NaT:
        return True
    if isinstance(x, bool | int | list | tuple | dict):
        return False
    try:
        return bool(pd.isna(x))
    except (TypeError, ValueError):
        return False


def _ok(x: Any) -> bool:
    """``!is.na(x) && nzchar(x)`` for one value."""
    return not _na(x) and as_character(x) != ""


def _pstr(x: Any) -> str:
    """``paste()`` of one value: ``NA`` is ``"NA"``."""
    if _na(x):
        return "NA"
    return x if isinstance(x, str) else str(as_character(x))


def _key(a: Any, b: Any) -> str:
    """``paste(a, b, sep = "\\x01")``."""
    return f"{_pstr(a)}\x01{_pstr(b)}"


def _vals(df: pd.DataFrame | None, col: str) -> list[Any] | None:
    """A column's values as a list (``None`` for NA), or ``None`` when absent."""
    if df is None or col not in df.columns:
        return None
    s = df[col]
    if isinstance(s, pd.DataFrame):  # duplicated names: R's `$` takes the first
        s = s.iloc[:, 0]
    return [None if _na(v) else v for v in s.tolist()]


def _names(df: Any) -> list[str]:
    return [str(c) for c in df.columns] if isinstance(df, pd.DataFrame) else []


def _ncol(df: Any) -> int:
    return df.shape[1] if isinstance(df, pd.DataFrame) else 0


def _nrow(df: Any) -> int:
    return len(df) if isinstance(df, pd.DataFrame) else 0


def _column(df: pd.DataFrame, name: str) -> pd.Series:
    """``df[[name]]``: the first column called *name*."""
    for j, c in enumerate(df.columns):
        if str(c) == name:
            return df.iloc[:, j]
    raise KeyError(name)


def _unique(values: Iterable[Any]) -> list[Any]:
    """R ``unique()`` (NA kept once, first-appearance order)."""
    out: list[Any] = []
    seen: set[Any] = set()
    has_na = False
    for v in values:
        if _na(v):
            if not has_na:
                has_na = True
                out.append(None)
            continue
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _esc(x: str) -> str:
    """``gsub("([][{}().^$*+?|\\\\-])", "\\\\\\1", x)``: escape regex metacharacters."""
    return "".join("\\" + c if c in "][{}().^$*+?|\\-" else c for c in x)


def _num_via_chr(x: Any) -> list[float | None]:
    """``suppressWarnings(as.numeric(as.character(x)))``."""
    return [as_float(s) for s in as_text(x)]


def _as_integer_str(s: Any) -> int | None:
    """``as.integer()`` of one string (truncation; NA when not a number / too big)."""
    if _na(s):
        return None
    v = as_float(str(s))
    if v is None or math.isnan(v) or math.isinf(v) or abs(v) >= 2**31:
        return None
    return int(v)


def _make_unique(names: Sequence[str]) -> list[str]:
    """R ``make.unique()``."""
    seen: dict[str, int] = {}
    taken = set(names)
    out: list[str] = []
    for n in names:
        if n not in seen:
            seen[n] = 0
            out.append(n)
            continue
        k = seen[n]
        while True:
            k += 1
            cand = f"{n}.{k}"
            if cand not in taken:
                break
        seen[n] = k
        taken.add(cand)
        out.append(cand)
    return out


def _sub_df(df: pd.DataFrame, keep: Sequence[bool]) -> pd.DataFrame:
    """``df[, keep, drop = FALSE]``: R makes duplicated names unique."""
    idx = [j for j, k in enumerate(keep) if k]
    out = df.iloc[:, idx].copy()
    names = [str(c) for c in out.columns]
    if len(set(names)) < len(names):
        out.columns = _make_unique(names)
    return out


def _llm(**kwargs: Any) -> Any:
    """Call :func:`metacheck.llm.core.llm` (a hook tests replace)."""
    from metacheck.llm.core import llm

    return llm(**kwargs)


def _llm_try(**kwargs: Any) -> Any:
    """``tryCatch(llm(...), error = function(e) NULL)``."""
    try:
        return _llm(**kwargs)
    except Exception:
        return None


def _llm_use() -> bool:
    from metacheck.llm.core import llm_use

    return bool(llm_use())


def _resolve_model(model: Any) -> Any:
    if model is not None:
        return model
    from metacheck.llm.core import llm_model

    return llm_model()


def _strip(resp: Any, wrapper: str) -> Any:
    from metacheck.datacheck.files import _strip_llm_wrapper

    return _strip_llm_wrapper(resp, wrapper)


def _resp_model(resp: Any) -> str | None:
    """``attr(resp, "llm")$model %||% NA``."""
    info = getattr(resp, "attrs", {}).get("llm") if resp is not None else None
    if isinstance(info, Mapping):
        m = info.get("model")
        return None if _na(m) else m
    return None


def _first(x: Any) -> Any:
    """``x[[1]]`` of a response column (``NULL`` for an absent / empty column)."""
    if x is None or len(x) == 0:
        return None
    return x[0]


def _is_paper(x: Any) -> bool:
    from metacheck.papers.model import is_paper

    return bool(is_paper(x))


def _is_paper_list(x: Any) -> bool:
    from metacheck.papers.model import is_paper_list

    return bool(is_paper_list(x))


def _paper_text(p: Any) -> pd.DataFrame | None:
    t = getattr(p, "text", None)
    return t if isinstance(t, pd.DataFrame) else None


def _has_text(p: Any) -> bool:
    """``.is_paper(p) && !is.null(p$text) && nrow(p$text) > 0``."""
    if not _is_paper(p):
        return False
    t = _paper_text(p)
    return t is not None and len(t) > 0


def _paper_hay(p: Any) -> str:
    """``paste(as.character(p$text$text), collapse = " \\n ")`` ('' without text)."""
    if not _has_text(p):
        return ""
    t = _paper_text(p)
    assert t is not None
    vals = t["text"].tolist() if "text" in t.columns else []
    return " \n ".join(_pstr(v) for v in vals)


class _PaperForFile:
    """``paper_for_file()``: the paper owning a data file (per-file on a paper list)."""

    def __init__(self, paper: Any, labels_df: pd.DataFrame | None) -> None:
        self.paper = paper
        self.file_pid: dict[str, Any] = {}
        pids = _vals(labels_df, "paper_id")
        files = _vals(labels_df, "source_file")
        if pids is not None and files is not None:
            for f, pid in zip(files, pids, strict=True):
                k = _pstr(f)
                if k not in self.file_pid:  # a named vector: the first match
                    self.file_pid[k] = pid
        self._hay: dict[str, str] = {}

    def __call__(self, file: Any) -> Any:
        pid = self.file_pid.get(_pstr(file))
        if _na(pid) or not _is_paper_list(self.paper):
            return self.paper
        try:
            return self.paper[str(pid)]
        except (KeyError, IndexError, TypeError):
            return self.paper

    def hay(self, file: Any) -> str:
        k = _pstr(file)
        if k not in self._hay:
            self._hay[k] = _paper_hay(self(file))
        return self._hay[k]


def _text_search(paper: Any, pattern: Any, **kwargs: Any) -> pd.DataFrame | None:
    """``tryCatch(text_search(...), error = function(e) NULL)``."""
    from metacheck.text.search import text_search

    try:
        res = text_search(paper, pattern=pattern, return_="sentence", ignore_case=True, **kwargs)
    except Exception:
        return None
    return res if isinstance(res, pd.DataFrame) else None


def _sentences(res: pd.DataFrame | None) -> list[str]:
    """``unique(trimws(as.character(sents$text)))`` without empty strings."""
    if res is None or len(res) == 0 or "text" not in res.columns:
        return []
    s = _unique(trimws(_pstr(v)) if not _na(v) else None for v in res["text"].tolist())
    return [x for x in s if x is None or x != ""]


# -----------------------------------------------------------------------------
# report tabset
# -----------------------------------------------------------------------------


def codebook_file_tabset(tbl: pd.DataFrame) -> list[Any] | None:
    """One column-documentation table per source file inside a Quarto tabset.

    Port of ``codebook_file_tabset()``. R pastes the blocks into one string;
    here they are report blocks (the tabset fences, a ``## file`` heading and
    a :func:`~metacheck.report.scroll_table` per file), which joined with
    blank lines is R's text. ``None`` when *tbl* has no source files.
    """
    from metacheck.report import scroll_table

    if "source_file" not in tbl.columns or len(tbl) == 0:
        return None
    rows: dict[Any, list[int]] = {}
    for i, f in enumerate(_vals(tbl, "source_file") or []):
        rows.setdefault(f, []).append(i)
    rest = [j for j, c in enumerate(tbl.columns) if c != "source_file"]
    # at most `_report_file_tabs()` files, with a note when there are more (metacheck 0.4.4.19)
    from metacheck.report.blocks import _report_file_tabs

    shown, note = _report_file_tabs(list(rows))
    blocks: list[Any] = [note] if note is not None else []
    blocks.append("::: {.panel-tabset}")
    for f in shown:
        idx = rows[f]
        sub_tbl = tbl.iloc[idx, rest].reset_index(drop=True)
        blocks += [f"## {_pstr(f)}", scroll_table(sub_tbl, maxrows=25)]
    blocks.append(":::")
    return blocks


# -----------------------------------------------------------------------------
# LLM tier 1: unstructured codebook text
# -----------------------------------------------------------------------------

_PARSE_PROMPT = " ".join(
    [
        "You are extracting variable definitions from a psychology research codebook or README.",
        "For each variable that has both a name and a verbatim description, return the exact",
        "variable name, the description copied verbatim (do not paraphrase), and the experiment",
        "or study heading it appears under (empty if none). Omit variables without a description.",
    ]
)


def codebook_parse_llm(
    lines: Sequence[str],
    src: str,
    model: Any = None,
    params: Mapping[str, Any] | None = None,
    max_chunks: int = 10,
) -> pd.DataFrame | None:
    """Parse unstructured codebook text (lines) into variable definitions with an LLM.

    Port of ``codebook_parse_llm()``: lines are sent in blocks of 100, at
    most *max_chunks* calls. Returns a data frame (``attrs["llm_model"]``
    names the model) or ``None``.
    """
    from metacheck._r import bind_rows
    from metacheck.datacheck.columns import _infer_group
    from metacheck.llm.types import type_array, type_object, type_string

    lines = list(lines)
    chunks = [lines[i : i + 100] for i in range(0, len(lines), 100)]
    chunks = chunks[: max(0, min(len(chunks), int(max_chunks)))]
    type_spec = type_object(
        variables=type_array(
            type_object(
                variable_name=type_string("Exact variable name/code in the data file"),
                label=type_string("Verbatim description text from the codebook"),
                experiment_context=type_string(
                    "Experiment/study heading if stated, else empty", required=False
                ),
            )
        )
    )
    from metacheck.archives._parallel import map_ordered
    from metacheck.llm.core import _llm_workers

    out: list[pd.DataFrame] = []
    model_used: str | None = None
    resolved_model = _resolve_model(model)
    prm = dict(params or {})
    chunk_texts = ["\n".join(_pstr(x) for x in ch) for ch in chunks]

    def _parse_one(txt: str) -> Any:
        return _strip(
            _llm_try(
                text=pd.DataFrame({"text": [txt]}),
                text_col="text",
                system_prompt=_PARSE_PROMPT,
                type=type_spec,
                model=resolved_model,
                params=dict(prm),
                phase="Parsing codebook",
            ),
            "variables",
        )

    w = _llm_workers(resolved_model)
    resps = (
        map_ordered(_parse_one, chunk_texts, workers=min(w, len(chunk_texts)))
        if w > 1 and len(chunk_texts) > 1
        else [_parse_one(t) for t in chunk_texts]
    )
    for resp in resps:
        if not isinstance(resp, pd.DataFrame) or len(resp) == 0:
            continue
        if model_used is None:
            model_used = _resp_model(resp)
        vn = _vals(resp, "variable_name") or []
        keep = [not _na(v) and trimws(_pstr(v)) != "" for v in vn]
        if not any(keep):
            continue
        labels = _vals(resp, "label")
        if labels is None:
            raise ValueError("arguments imply differing number of rows")
        if "experiment_context" in resp.columns:
            ec = [
                None if _na(v) else as_character(v)
                for v, k in zip(_vals(resp, "experiment_context") or [], keep, strict=True)
                if k
            ]
        else:
            ec = [None]
        n = sum(keep)
        group = _infer_group(ec)
        if len(group) == 1 and n != 1:
            group = group * n
        out.append(
            pd.DataFrame(
                {
                    "codebook_variable": pd.Series(
                        [as_character(v) for v, k in zip(vn, keep, strict=True) if k],
                        dtype="string",
                    ),
                    "label": pd.Series(
                        [
                            None if _na(v) else as_character(v)
                            for v, k in zip(labels, keep, strict=True)
                            if k
                        ],
                        dtype="string",
                    ),
                    "codebook_source": pd.Series([src] * n, dtype="string"),
                    "group": pd.Series(group, dtype="string"),
                    "parse_method": pd.Series(["llm"] * n, dtype="string"),
                }
            )
        )
    if not out:
        return None
    res = bind_rows(out)
    res.attrs["llm_model"] = model_used
    return res


# -----------------------------------------------------------------------------
# dictionaries and paper-text scanning
# -----------------------------------------------------------------------------

#: ``.scale_stopwords``
_SCALE_STOPWORDS = frozenset(
    [
        "scale",
        "agree",
        "disagree",
        "strongly",
        "never",
        "always",
        "sometimes",
        "often",
        "rarely",
        "please",
        "following",
        "statement",
        "question",
        "response",
        "really",
        "think",
        "feel",
        "would",
        "about",
        "which",
        "there",
        "their",
        "other",
        "because",
        "being",
    ]
)


def _scale_dictionary() -> pd.DataFrame:
    """``.scale_dictionary()``: the curated ``scales`` dataset."""
    try:
        from metacheck.datacheck.scales import scales

        d = scales()
    except Exception:
        d = None
    if d is None:
        d = pd.DataFrame(
            {k: pd.Series([], dtype="string") for k in ("name", "acronym", "code", "source")}
        )
    return d


def _task_dictionary() -> pd.DataFrame:
    """``.task_dictionary()``: the ``tasks`` dataset."""
    try:
        from metacheck.datacheck.tasks import tasks

        d = tasks()
    except Exception:
        d = None
    if d is None:
        d = pd.DataFrame(
            {k: pd.Series([], dtype="string") for k in ("name", "acronym", "code", "atlas_id")}
        )
    return d


@functools.lru_cache(maxsize=8192)
def _scale_text_pattern(name: str, acronym: str | None) -> str:
    """Regex matching an instrument in running text: its full name or its acronym.

    Port of ``.scale_text_pattern()``: the name as whole words, its words joined by
    the class the name was split on (so every name matches itself: colons, brackets,
    dashes), OR the acronym as a whole word in the capitals the dictionary gives it
    (BRIEF, TOLD, FAST and BIAS are ordinary words too; NA acronym: name only).
    """
    from metacheck.utils import _regex_escape

    toks = [t for t in strsplit([name], "[^A-Za-z0-9]+")[0] if t != ""]
    parts = ["\\b" + "[^A-Za-z0-9]*".join(_regex_escape(t) for t in toks) + "\\b"] if toks else []
    if acronym is not None and acronym != "":
        parts.append("(?-i:\\b" + _regex_escape(acronym) + "\\b)")
    return "|".join(parts)


def _dict_patterns(dict_df: pd.DataFrame, with_acronym: bool = True) -> list[str]:
    names = _vals(dict_df, "name") or []
    acr = _vals(dict_df, "acronym") or [None] * len(names)
    return [
        _scale_text_pattern(_pstr(n), (None if _na(a) else str(a)) if with_acronym else None)
        for n, a in zip(names, acr, strict=True)
    ]


@functools.lru_cache(maxsize=8)
def _folded(hay: str) -> str:
    """*hay* folded for grepl()'s literal prefilter, once per text."""
    from metacheck._r.regex import fold

    return fold(hay)


def _safe_grepl(pat: str, hay: str) -> bool:
    """``isTRUE(tryCatch(grepl(pat, hay, perl = TRUE, ignore.case = TRUE), ...))``.

    The dictionary scans test hundreds of patterns against one paper's text:
    the text is folded once (:func:`_folded`), and a pattern is compiled only
    when one of its literals is in it.
    """
    from metacheck._r.regex import detector

    try:
        match = detector(pat, ignore_case=True, perl=True)
        return match(hay, _folded(hay) if match.folds else None)
    except Exception:
        return False


def _safe_detect_many(pats: list[str], hay: str) -> list[bool]:
    """``[_safe_grepl(p, hay) for p in pats]``, with the text folded once and only
    the patterns whose required literals are all in it run (``detect_many``)."""
    from metacheck._r.regex import detect_many

    try:
        return detect_many(pats, hay, ignore_case=True, perl=True)
    except Exception:  # a pattern that does not compile: each one on its own, as R's tryCatch
        return [_safe_grepl(p, hay) for p in pats]


def _scan_paper_with_dict(paper: Any, dict_df: pd.DataFrame | None) -> list[str]:
    """Instruments of a dictionary named (by name or acronym) in a paper's text.

    Port of ``.scan_paper_with_dict()``.
    """
    if not _has_text(paper):
        return []
    if dict_df is None or len(dict_df) == 0:
        return []
    hay = _paper_hay(paper)
    names = _vals(dict_df, "name") or []
    pats = _dict_patterns(dict_df)
    return _unique(n for n, found in zip(names, _safe_detect_many(pats, hay), strict=True) if found)


def _scan_paper_for_scales(paper: Any) -> list[str]:
    """Port of ``.scan_paper_for_scales()``: ``scales`` instruments named in the text."""
    return _scan_paper_with_dict(paper, _scale_dictionary())


def _scan_paper_for_tasks(paper: Any) -> list[str]:
    """Port of ``.scan_paper_for_tasks()``: ``tasks`` named in the text."""
    return _scan_paper_with_dict(paper, _task_dictionary())


def _scale_name_in_text(scale: str, sentences: Sequence[str]) -> bool:
    """Does a scale name (or its parenthesised acronym) appear in *sentences*?

    Port of ``.scale_name_in_text()``: full names match as fixed substrings,
    acronyms only at word boundaries.
    """
    if scale == "" or len(sentences) == 0:
        return False
    hay = " \n ".join(_pstr(s) for s in sentences).lower()
    needles = _unique([scale.lower(), sub("\\s*\\(.*\\)\\s*$", "", scale).lower()])
    needles = [n for n in needles if n is not None and len(n) >= 3]
    if any(n in hay for n in needles):
        return True
    from metacheck._r import regextract_all

    acr = regextract_all("\\(([A-Z][A-Za-z0-9-]{1,})\\)", scale)
    acr_l = _unique(None if a is None else gsub("[()]", "", a).lower() for a in acr)
    acr_l = [a for a in acr_l if a is not None and len(a) >= 2]
    if not acr_l:
        return False
    pat = "\\b(" + "|".join(_esc(a) for a in acr_l) + ")\\b"
    return bool(grepl(pat, hay, perl=True))


def _scale_paper_context(
    paper: Any, prefixes: Sequence[Any], labels: Sequence[Any], max_sent: int = 6
) -> list[str]:
    """Paper sentences mentioning a block's prefixes or its distinctive item words.

    Port of ``.scale_paper_context()``.
    """
    terms: list[str] = []
    pfx = _unique(
        p
        for p in prefixes
        if not _na(p) and p != "" and len(p) >= 3 and not grepl("^(col|var|item|value|resp)$", p)
    )
    if pfx:
        terms += [f"\\b{_esc(p)}\\b" for p in pfx]
    lab_txt = [lb for lb in labels if _ok(lb)]
    if lab_txt:
        words = list(strsplit([" ".join(lab_txt).lower()], "[^a-z]+")[0])
        words = [w for w in words if len(w) >= 5]
        counts: dict[str, int] = {}
        for w in words:
            counts[w] = counts.get(w, 0) + 1
        alpha = sorted(counts, key=r_sort_key)  # table(): sorted names
        ranked = sorted(alpha, key=lambda w: counts[w])  # sort(): stable, rarest first
        ranked = [w for w in ranked if w not in _SCALE_STOPWORDS][:6]
        if ranked:
            terms += [f"\\b{w}\\b" for w in ranked]
    if not terms:
        return []
    sents = _sentences(_text_search(paper, terms))
    return [s for s in sents if s is not None][:max_sent]


# -----------------------------------------------------------------------------
# scale-name propagation
# -----------------------------------------------------------------------------


def _scale_name_prefixes(names: Sequence[Any]) -> list[Any]:
    from metacheck.datacheck.checks import _scale_name_prefix

    if not names:
        return []
    res = _scale_name_prefix(list(names))
    return list(res) if isinstance(res, list | tuple) else [res]


@overload
def _propagate_scale_by_prefix(labels_df: pd.DataFrame) -> pd.DataFrame: ...
@overload
def _propagate_scale_by_prefix(labels_df: None) -> None: ...
def _propagate_scale_by_prefix(labels_df: pd.DataFrame | None) -> pd.DataFrame | None:
    """Give unnamed same-file, same-prefix sibling columns their block's scale.

    Port of ``.propagate_scale_by_prefix()``: only fills empty cells, never
    overwrites; the first named column of a prefix wins.
    """
    if (
        labels_df is None
        or len(labels_df) == 0
        or not all(c in labels_df.columns for c in ("source_file", "column_name", "scale"))
    ):
        return labels_df
    scale = _vals(labels_df, "scale") or []
    named = [_ok(s) for s in scale]
    if not any(named):
        return labels_df
    has_source = "scale_source" in labels_df.columns
    conf = _vals(labels_df, "scale_confidence")
    if conf is None:
        conf = [None] * len(scale)
    src = _vals(labels_df, "scale_source") if has_source else None
    files = _vals(labels_df, "source_file") or []
    pref = _scale_name_prefixes(_vals(labels_df, "column_name") or [])
    new_scale, new_conf = list(scale), list(conf)
    new_src = list(src) if src is not None else None
    changed = False
    for f in _unique(f for f, n in zip(files, named, strict=True) if n):
        # R: NA == f is NA, which selects nothing usable
        in_f = [False] * len(files) if f is None else [ff == f for ff in files]
        map_scale: dict[Any, Any] = {}
        map_conf: dict[Any, Any] = {}
        map_src: dict[Any, Any] = {}
        for i, (a, n) in enumerate(zip(in_f, named, strict=True)):
            if a and n and pref[i] not in map_scale:
                map_scale[pref[i]] = scale[i]
                map_conf[pref[i]] = conf[i]
                if src is not None:
                    map_src[pref[i]] = src[i]
        for i, (a, n) in enumerate(zip(in_f, named, strict=True)):
            if a and not n and pref[i] in map_scale:
                # R looks the prefix up by name (map_scale[pref]): an empty or NA
                # prefix never matches a name, so those rows are set to NA.
                hit = pref[i] is not None and pref[i] != ""
                new_scale[i] = map_scale[pref[i]] if hit else None
                new_conf[i] = map_conf[pref[i]] if hit else None
                if new_src is not None:
                    new_src[i] = map_src[pref[i]] if hit else None
                changed = True
    if not changed:
        return labels_df
    out = labels_df.copy()
    out["scale"] = pd.Series(new_scale, index=out.index, dtype="string")
    if "scale_confidence" in out.columns:
        out["scale_confidence"] = pd.Series(new_conf, index=out.index, dtype="string")
    if new_src is not None:
        out["scale_source"] = pd.Series(new_src, index=out.index, dtype="string")
    return out


# -----------------------------------------------------------------------------
# rules-only scale and task matchers
# -----------------------------------------------------------------------------


def _norm_pref(x: Any) -> str | None:
    """``tolower(gsub("[^a-z0-9]", "", tolower(x)))``."""
    if _na(x):
        return None
    return str(gsub("[^a-z0-9]", "", str(x).lower()))


def _empty_scale_frame(n_detected: int | None = 0) -> pd.DataFrame:
    out = pd.DataFrame(
        {
            k: pd.Series([], dtype="string")
            for k in ("source_file", "column_name", "scale", "confidence", "scale_source")
        }
    )
    if n_detected is not None:
        out.attrs["n_detected"] = n_detected
    return out


def _scale_rows(file: Any, cols: Sequence[Any], scale: Any, conf: Any, source: Any) -> pd.DataFrame:
    n = len(cols)
    return pd.DataFrame(
        {
            "source_file": pd.Series([file] * n, dtype="string"),
            "column_name": pd.Series(list(cols), dtype="string"),
            "scale": pd.Series([scale] * n, dtype="string"),
            "confidence": pd.Series([conf] * n, dtype="string"),
            "scale_source": pd.Series([source] * n, dtype="string"),
        }
    )


def _bind_scale_rows(out: list[pd.DataFrame], n_detected: int | None) -> pd.DataFrame:
    from metacheck._r import bind_rows

    res = bind_rows(out) if out else _empty_scale_frame(None)
    res.attrs = {}
    if n_detected is not None:
        res.attrs["n_detected"] = n_detected
    return res


class _Wording:
    """Codebook wording (label + question) of data columns, keyed by file + column."""

    def __init__(self, labels_df: pd.DataFrame | None) -> None:
        self.index: dict[str, int] = {}
        files = _vals(labels_df, "source_file")
        cols = _vals(labels_df, "column_name")
        if files is not None and cols is not None:
            for i, (f, c) in enumerate(zip(files, cols, strict=True)):
                self.index.setdefault(_key(f, c), i)
        n = _nrow(labels_df)
        self.label = _vals(labels_df, "label") or [None] * n
        self.question = _vals(labels_df, "question")

    def rows(self, file: Any, cols: Sequence[Any]) -> list[int]:
        out = []
        for c in cols:
            i = self.index.get(_key(file, c))
            if i is not None:
                out.append(i)
        return out

    def parts(self, idx: Sequence[int]) -> list[Any]:
        """``c(labels_df$label[i], if (question) labels_df$question[i])``."""
        out = [self.label[i] for i in idx]
        if self.question is not None:
            out += [self.question[i] for i in idx]
        return out


@functools.lru_cache(maxsize=4)
def _acronym_index(acronyms: tuple[Any, ...]) -> dict[str, tuple[int, ...]]:
    """The dictionary rows of each normalised acronym (the dictionaries are fixed:
    built once, not per data file; shared, so the rows are tuples)."""
    index: dict[str, list[int]] = {}
    for i, a in enumerate(acronyms):
        k = _norm_pref(a)
        if k is not None:
            index.setdefault(k, []).append(i)
    return {k: tuple(v) for k, v in index.items()}


def _identify_scales_rules(
    previews: Mapping[str, Any] | None, labels_df: pd.DataFrame | None, paper: Any
) -> pd.DataFrame:
    """Rules-only scale namer against the ``scales`` dictionary (no LLM).

    Port of ``.identify_scales_rules()``: a detected Likert block's name
    prefix proposes dictionary instruments by acronym; the codebook wording
    or the paper text must name the instrument in full to confirm it
    (``high``); a lone, distinctive (>= 4 character) acronym with no
    corroboration is named ``medium``; otherwise the matcher abstains.
    Returns per-column rows with ``attrs["n_detected"]``.
    """
    from metacheck.datacheck.checks import _detect_scale_blocks
    from metacheck.datacheck.columns import _scale_match_items

    if not previews:
        return _empty_scale_frame()
    d = _scale_dictionary()
    if len(d) == 0:
        return _empty_scale_frame()
    names = _vals(d, "name") or []
    acronyms = _vals(d, "acronym") or [None] * len(names)
    akey_index = _acronym_index(tuple(acronyms))
    wording = _Wording(labels_df)
    pff = _PaperForFile(paper, labels_df)

    def cand_for_prefix(pfx: Any) -> Sequence[int]:
        p = _norm_pref(pfx)
        if p is None or p == "":
            return ()
        return akey_index.get(p, ())

    def wording_of(file: Any, cols: Sequence[Any]) -> str:
        idx = wording.rows(file, cols)
        if not idx:
            return ""
        return " ".join(_pstr(x) for x in wording.parts(idx) if _ok(x))

    name_pats: dict[int, str] = {}

    def corroborates(i: int, hay: str) -> bool:
        if hay == "":
            return False
        if i not in name_pats:
            name_pats[i] = _scale_text_pattern(_pstr(names[i]), None)
        return _safe_grepl(name_pats[i], hay)

    def n_items_matched(i: int, file: Any, cols: Sequence[Any]) -> int:
        ref = _scale_reference_cb(_scale_ref_code_cb(names[i], d))
        if ref is None:
            return 0
        w: dict[str, Any] = {}
        for c in cols:
            idx = wording.rows(file, [c])
            if not idx:
                w[c] = None
                continue
            parts = [x for x in wording.parts(idx) if _ok(x)]
            w[c] = parts[0] if parts else None
        m = _scale_match_items(w, ref)
        if m is None:
            return 0
        return int(m["ref_item_id"].notna().sum())

    out: list[pd.DataFrame] = []
    n_detected = 0
    for file, df in previews.items():
        if df is None or _ncol(df) < _SCALE_MIN_ITEMS:
            continue
        blocks = _detect_scale_blocks(df)
        if not blocks:
            continue
        n_detected += 1
        all_names = _names(df)
        for cols in blocks:
            nms = [all_names[j] for j in cols]
            prefix = _scale_name_prefixes([nms[0]])[0]
            cand = cand_for_prefix(prefix)
            if not cand:
                continue
            cb_hay = wording_of(file, nms)
            pp_hay = pff.hay(file)
            corr = [corroborates(i, cb_hay) or corroborates(i, pp_hay) for i in cand]
            pick: int | None = None
            conf: str | None = None
            n_corr = sum(corr)
            if n_corr == 1:
                pick = next(i for i, c in zip(cand, corr, strict=True) if c)
                conf = "high"
            elif n_corr > 1:
                cc = [i for i, c in zip(cand, corr, strict=True) if c]
                hits = [n_items_matched(i, file, nms) for i in cc]
                top = max(hits)
                if top >= 2 and hits.count(top) == 1:
                    pick = cc[hits.index(top)]
                    conf = "high"
            elif len(cand) == 1 and len(_norm_pref(acronyms[cand[0]]) or "NA") >= 4:
                pick = cand[0]
                conf = "medium"
            if pick is not None:
                out.append(_scale_rows(file, nms, names[pick], conf, "matched"))
    return _bind_scale_rows(out, n_detected)


_TASK_MARKER_RE = (
    "[._ -]?(rt|reaction[._ -]?time|response[._ -]?time|"
    "latency|acc|accuracy|correct|error|hit|miss)([._ -].*)?$"
)
_TASK_NAME_STOP = frozenset(["the", "a", "an", "of", "task", "test"])


def _first_tok(nm: Any) -> str:
    toks = strsplit([_pstr(nm).lower()], "[^a-z0-9]+")[0]
    toks = [t for t in toks if t != "" and t not in _TASK_NAME_STOP]
    return toks[0] if toks else ""


@functools.lru_cache(maxsize=4)
def _task_index(names: tuple[Any, ...], acronyms: tuple[Any, ...]) -> dict[str, tuple[int, ...]]:
    """The dictionary rows whose normalised acronym or first name token is each key,
    in row order (``which(akey == p | nkey == p)``; shared, so the rows are tuples)."""
    index: dict[str, list[int]] = {}
    for i, (n, a) in enumerate(zip(names, acronyms, strict=True)):
        for k in dict.fromkeys((_norm_pref(a), _norm_pref(_first_tok(n)))):
            if k is not None:
                index.setdefault(k, []).append(i)
    return {k: tuple(v) for k, v in index.items()}


def _identify_tasks_rules(
    previews: Mapping[str, Any] | None, labels_df: pd.DataFrame | None, paper: Any
) -> pd.DataFrame:
    """Rules-only behavioural-task namer against the ``tasks`` dictionary.

    Port of ``.identify_tasks_rules()``: a file with rt / accuracy data
    proposes a task by its column prefix (acronym or first name token); the
    paper text must name the task in full (``high``), a lone distinctive
    prefix is ``medium``, several corroborated variants abstain.
    """
    from metacheck.datacheck.checks import (
        _detect_accuracy_blocks,
        _detect_task_columns,
        _is_task_data,
    )

    if not previews:
        return _empty_scale_frame()
    d = _task_dictionary()
    if len(d) == 0:
        return _empty_scale_frame()
    names = _vals(d, "name") or []
    acronyms = _vals(d, "acronym") or [None] * len(names)
    task_index = _task_index(tuple(names), tuple(acronyms))
    pff = _PaperForFile(paper, labels_df)
    name_pats: dict[int, str] = {}

    def corroborates(i: int, file: Any) -> bool:
        hay = pff.hay(file)
        if hay == "":
            return False
        if i not in name_pats:
            name_pats[i] = _scale_text_pattern(_pstr(names[i]), None)
        return _safe_grepl(name_pats[i], hay)

    out: list[pd.DataFrame] = []
    n_detected = 0
    for file, df in previews.items():
        if df is None or not isinstance(df, pd.DataFrame) or df.shape[1] == 0:
            continue
        if not _is_task_data(df):
            continue
        n_detected += 1
        task_cols = _detect_task_columns(df)
        acc_blocks = _detect_accuracy_blocks(df)
        all_names = _names(df)
        groups: list[list[str]] = [[c] for c in (_vals(task_cols, "column_name") or [])]
        groups += [[all_names[j] for j in b] for b in acc_blocks]
        for cols in groups:
            pfx = _scale_name_prefixes([cols[0]])[0]
            pfx = sub(_TASK_MARKER_RE, "", pfx, perl=True)
            pfx = sub("[._ -]+$", "", pfx) if pfx is not None else None
            # gsub(): the anchored pattern matches at most once
            p = _norm_pref(pfx)
            if p is None or p == "" or len(p) < 3:
                continue
            cand = task_index.get(p, ())
            if not cand:
                continue
            corr = [corroborates(i, file) for i in cand]
            n_corr = sum(corr)
            pick: int | None = None
            conf: str | None = None
            if n_corr == 1:
                pick = next(i for i, c in zip(cand, corr, strict=True) if c)
                conf = "high"
            elif n_corr > 1:
                continue
            elif len(cand) == 1 and len(p) >= 4:
                pick = cand[0]
                conf = "medium"
            if pick is None:
                continue
            out.append(_scale_rows(file, cols, names[pick], conf, "task_matched"))
    return _bind_scale_rows(out, n_detected)


# -----------------------------------------------------------------------------
# prefix-group scale pipeline: stems, item / derived split
# -----------------------------------------------------------------------------


def _scale_prefix_of(nm: Any) -> Any:
    """Leading abbreviation of a column name (port of ``.scale_prefix_of()``)."""
    if isinstance(nm, str) or nm is None:
        if nm is None:
            return None
        x = str(trimws(nm))
        seg = str(sub("[_. -].*$", "", x))
        if seg == x:
            seg = str(sub("[0-9]+$", "", x))
        return seg
    return [_scale_prefix_of(s) for s in as_text(nm)]


_ALNUM = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789")


def _scale_shared_stem(a: str, b: str) -> str:
    """Leading stem shared by two names, trailing separators trimmed.

    Port of ``.scale_shared_stem()``.
    """
    n = min(len(a), len(b))
    if n == 0:
        return ""
    k = 0
    for i in range(n):
        if a[i] != b[i]:
            break
        k = i + 1
    if k == 0:
        return ""
    s = a[:k]
    j = len(s)
    while j > 0 and s[j - 1] not in _ALNUM:
        j -= 1
    return s[:j]


def _scale_alpha_prefix(nm: str) -> str:
    """Leading run of a name up to the first digit, trailing separator trimmed, lowercased.

    Port of ``.scale_alpha_prefix()``.
    """
    cut = len(nm)
    for i, ch in enumerate(nm):
        if "0" <= ch <= "9":
            cut = i
            break
    p = nm[:cut].rstrip("._ -")
    return p.lower()


def _scale_loop_base(stem: str) -> str:
    """Instrument base of a stem with a trailing loop/stimulus index removed.

    Port of ``.scale_loop_base()`` (``POWER.PP170`` -> ``power``).
    """
    s = (stem or "").lower()
    base = sub("[._ -]?[a-z]*[0-9]+$", "", s, perl=True)
    base = sub("[._ -]+$", "", base)
    n_letters = sum(1 for ch in base if "a" <= ch <= "z")
    return base if n_letters >= 2 else s


_NUM_ONLY_CHARS = frozenset("0123456789")


def _num_only(r: str) -> bool:
    """``grepl("^[._ -]?[0-9]*$", r)``."""
    if r[:1] in ("._ -") and r[:1] != "":
        r = r[1:]
    return all(ch in _NUM_ONLY_CHARS for ch in r)


def _scale_same_number_run(a: str, b: str) -> bool:
    """Do two adjacent columns differ only by item number? Port of ``.scale_same_number_run()``."""
    stem = _scale_shared_stem(a, b)
    if stem == "":
        return False
    ra = a[len(stem) :]
    rb = b[len(stem) :]
    return _num_only(ra) and _num_only(rb)


#: ``.AGG_TOKEN_RE``
_AGG_TOKEN_RE = "(sum|mean|total|score|avg|average|index|composite|check|count)$"  # noqa: S105


def _col_looks_like_total(st: Mapping[str, Any] | None) -> bool | None:
    """Port of ``.col_looks_like_total()``: non-integer or spread > 10 (NA without data)."""
    if st is None:
        return None
    return (not st["int"]) or (math.isfinite(st["rng"]) and st["rng"] > 10)


def _scale_split_items(
    cols: Sequence[str],
    df: pd.DataFrame | None = None,
    min_items: int = _SCALE_MIN_ITEMS,
    marked: Sequence[str] = (),
) -> dict[str, Any]:
    """Split a prefix block into genuine items and derived (sum / mean / check) columns.

    Port of ``.scale_split_items()``: returns ``{"items", "derived",
    "totals_only"}``. Reader-invented placeholder names are dropped first;
    a block that would fall below *min_items* items is kept whole.
    """
    from metacheck.datacheck.checks import _is_placeholder_name

    cols = list(cols)
    ph = _is_placeholder_name(cols) if cols else []
    cols = [c for c, p in zip(cols, ph, strict=True) if not p]

    def keep_all(totals_only: bool = False) -> dict[str, Any]:
        return {"items": list(cols), "derived": [], "totals_only": totals_only}

    if len(cols) < min_items:
        return keep_all()
    suffix = sub("^.*?[._ -]", "", cols)
    ends_num = grepl("[0-9]$", cols)
    is_word = grepl("[A-Za-z]$", cols)
    agg_a = grepl(_AGG_TOKEN_RE, [None if s is None else s.lower() for s in suffix])
    agg_b = grepl(_AGG_TOKEN_RE, [None if c is None else c.lower() for c in cols])
    agg_token = [a or b for a, b in zip(agg_a, agg_b, strict=True)]
    agg_word = [
        str(sub("^.*?([a-z]+)$", r"\1", c.lower())) if ag else None
        for ag, c in zip(agg_token, cols, strict=True)
    ]
    word_counts: dict[str, int] = {}
    for w in agg_word:
        if w is not None:
            word_counts[w] = word_counts.get(w, 0) + 1
    shared = {w for w, cnt in word_counts.items() if cnt > len(cols) / 2}
    agg_token = [ag and (w not in shared) for ag, w in zip(agg_token, agg_word, strict=True)]

    numbered_block = sum(ends_num) / len(cols) >= 0.5
    marked_set = set(marked)
    name_flag = [
        False if c in marked_set else (ag or (numbered_block and w and not e))
        for c, ag, w, e in zip(cols, agg_token, is_word, ends_num, strict=True)
    ]
    n = len(cols)
    value_flag = [False] * n
    abs_total: list[bool | None] = [None] * n
    if df is not None and all(c in set(_names(df)) for c in cols):
        stats: list[dict[str, Any] | None] = []
        for c in cols:
            v = [x for x in _num_via_chr(_column(df, c)) if x is not None and math.isfinite(x)]
            if not v:
                stats.append(None)
                continue
            stats.append({"rng": max(v) - min(v), "int": all(float(x).is_integer() for x in v)})
        abs_total = [_col_looks_like_total(st) for st in stats]
        item_idx = [i for i in range(n) if not name_flag[i]]
        if len(item_idx) >= 2:
            item_rngs = [stats[i]["rng"] for i in item_idx if stats[i] is not None]  # type: ignore[index]
            item_int = [stats[i]["int"] for i in item_idx if stats[i] is not None]  # type: ignore[index]
            med_rng = statistics.median(item_rngs) if item_rngs else math.nan
            items_are_integer = bool(item_int) and sum(item_int) / len(item_int) >= 0.5
            for j in range(n):
                st = stats[j]
                if st is None:
                    continue
                wider = math.isfinite(med_rng) and med_rng > 0 and st["rng"] > 1.5 * med_rng
                non_int = items_are_integer and not st["int"]
                if wider or non_int:
                    value_flag[j] = True
    rest = [i for i in range(n) if not name_flag[i]]
    totals_only = False
    if rest:
        at = [abs_total[i] for i in rest]
        if all(a is not None for a in at) and sum(bool(a) for a in at) / len(at) >= 0.8:
            totals_only = True
    derived_mask = [a or b for a, b in zip(name_flag, value_flag, strict=True)]
    if sum(not m for m in derived_mask) < min_items:
        return keep_all(totals_only=totals_only)
    return {
        "items": [c for c, m in zip(cols, derived_mask, strict=True) if not m],
        "derived": [c for c, m in zip(cols, derived_mask, strict=True) if m],
        "totals_only": totals_only,
    }


def _scale_split_by_correlation(
    cols: Sequence[str],
    df: pd.DataFrame | None,
    min_part: int = 3,
    max_items: int = 200,
) -> list[list[str]]:
    """Split a group of items into separate scales using inter-item correlations.

    Port of ``R/mod-codebook_check.R::.scale_split_by_correlation()``: average-linkage
    clustering on ``1 - |r|``, cut in two; a cut is kept only when both parts have at
    least *min_part* items, mean ``|r|`` between parts is under half the mean ``|r|``
    within parts, and the parts also differ in name pattern or answer range.
    """
    import numpy as np
    from scipy.cluster.hierarchy import fcluster, linkage
    from scipy.spatial.distance import squareform

    from metacheck.datacheck.scale_reliability import _to_numeric_array

    col_list = [str(c) for c in cols]
    if (
        df is None
        or len(col_list) < 2 * min_part
        or len(col_list) > max_items
        or not all(c in set(_names(df)) for c in col_list)
    ):
        return [col_list]

    arrs = [_to_numeric_array(_column(df, c)) for c in col_list]
    for arr in arrs:
        valid = arr[~np.isnan(arr)]
        if valid.size < 2 or not (
            math.isfinite(float(np.std(valid, ddof=1))) and float(np.std(valid, ddof=1)) > 0.0
        ):
            return [col_list]

    x_df = pd.DataFrame(dict(enumerate(arrs)))
    r_mat = x_df.corr().to_numpy(dtype=np.float64)
    if bool(np.isnan(r_mat).any()):
        return [col_list]

    look = {c: re.sub(r"[0-9]+", "#", c.lower()) for c in col_list}
    rng: dict[str, str] = {}
    for c, arr in zip(col_list, arrs, strict=True):
        valid = arr[~np.isnan(arr)]
        rng[c] = f"{as_character(float(valid.min()))}-{as_character(float(valid.max()))}"
    pos = {c: i for i, c in enumerate(col_list)}

    def split_rec(cc: list[str]) -> list[list[str]]:
        if len(cc) < 2 * min_part:
            return [cc]
        idx = [pos[c] for c in cc]
        sub_r = r_mat[np.ix_(idx, idx)]
        dist = np.clip(1.0 - np.abs(sub_r), 0.0, None)
        np.fill_diagonal(dist, 0.0)
        dist = 0.5 * (dist + dist.T)
        z = linkage(squareform(dist, checks=False), method="average")
        cl = fcluster(z, 2, criterion="maxclust")
        a = [c for c, g in zip(cc, cl, strict=True) if g == 1]
        b = [c for c, g in zip(cc, cl, strict=True) if g == 2]
        if len(a) < min_part or len(b) < min_part:
            return [cc]
        ia = [pos[c] for c in a]
        ib = [pos[c] for c in b]
        ra = np.abs(r_mat[np.ix_(ia, ia)])
        rb = np.abs(r_mat[np.ix_(ib, ib)])
        within_vals = np.concatenate(
            [ra[np.triu_indices(len(a), k=1)], rb[np.triu_indices(len(b), k=1)]]
        )
        within = float(np.mean(within_vals))
        between = float(np.mean(np.abs(r_mat[np.ix_(ia, ib)])))
        if between >= within / 2.0:
            return [cc]
        if ({look[c] for c in a} & {look[c] for c in b}) and (
            {rng[c] for c in a} & {rng[c] for c in b}
        ):
            return [cc]
        return [*split_rec(a), *split_rec(b)]

    parts = split_rec(col_list)
    parts.sort(key=lambda part: pos[part[0]])
    return parts


def _scale_marked_join_ok(
    unmarked: Sequence[str],
    marked: Sequence[str],
    df: pd.DataFrame | None,
    max_items: int = 200,
) -> bool:
    """Whether reverse-marked columns correlate with the unmarked items (``.scale_marked_join_ok()``)."""
    import numpy as np

    from metacheck.datacheck.scale_reliability import _to_numeric_array

    unm = [str(c) for c in unmarked]
    mrk = [str(c) for c in marked]
    cols = [*unm, *mrk]
    if df is None or not all(c in set(_names(df)) for c in cols) or len(cols) > max_items:
        return True
    arrs = [_to_numeric_array(_column(df, c)) for c in cols]
    x_df = pd.DataFrame(dict(enumerate(arrs)))
    r_mat = x_df.corr().to_numpy(dtype=np.float64)
    nu = len(unm)
    within = np.abs(r_mat[:nu, :nu])[np.triu_indices(nu, k=1)]
    between = np.abs(r_mat[nu:, :nu]).ravel()
    w_fin = within[np.isfinite(within)]
    b_fin = between[np.isfinite(between)]
    if w_fin.size == 0 or b_fin.size == 0:
        return True
    return bool(float(np.mean(b_fin)) >= float(np.mean(w_fin)) / 2.0)


def _scale_group_index(labels_df: pd.DataFrame | None) -> dict[Any, list[tuple[Any, Any]]] | None:
    """File -> (column, block stem) pairs of ``labels_df$scale_group`` (``None`` without it)."""
    if (
        labels_df is None
        or "scale_group" not in labels_df.columns
        or not all(c in labels_df.columns for c in ("source_file", "column_name"))
    ):
        return None
    out: dict[Any, list[tuple[Any, Any]]] = {}
    for c, g, f in zip(
        _vals(labels_df, "column_name") or [],
        _vals(labels_df, "scale_group") or [],
        _vals(labels_df, "source_file") or [],
        strict=True,
    ):
        if _ok(g) and f is not None:
            out.setdefault(f, []).append((c, g))
    return out


def _scale_group_args(
    df: pd.DataFrame,
    file: Any,
    labels_df: pd.DataFrame | None,
    index: dict[Any, list[tuple[Any, Any]]] | None = None,
) -> dict[str, Any]:
    """QSF / Qualtrics arguments of :func:`_scale_prefix_groups` for one file.

    Port of ``.scale_group_args()``: ``scale_group`` is a list of (column,
    block stem) pairs from a parsed ``.qsf`` (R's named vector), ``qualtrics``
    whether the file is a Qualtrics export (only asked without a ``.qsf`` map).
    *index* is :func:`_scale_group_index` of *labels_df*, when already built.
    """
    from metacheck.datacheck.checks import data_check_is_qualtrics

    if index is None:
        index = _scale_group_index(labels_df)
    sg = (index or {}).get(file) or None
    return {"scale_group": sg, "qualtrics": sg is None and bool(data_check_is_qualtrics(df))}


# -----------------------------------------------------------------------------
# paradata: columns nobody measured
# -----------------------------------------------------------------------------

#: ``.PARADATA_CHANNEL_RE``
_PARADATA_CHANNEL_RE = (
    "(^|[_. -])("
    "trial_index|stimulus_type|stimulus_description|response_time|"
    "response_validation_time|validation_time|response_option_index|"
    "response_description|first[_ ]?click|last[_ ]?click|page[_ ]?submit|"
    "click[_ ]?count|timing|timer|reaction[_ ]?time"
    ")([_. -]|$)"
)

#: ``.QUALTRICS_TIMER_RE``
_QUALTRICS_TIMER_RE = (
    "(first[_. -]?click|last[_. -]?click|page[_. -]?submit|click[_. -]?count)([_. -]|$)|"
    "tim(e|ing)[_. -]*(first|last|page|click)|timing([_. -]|$)"
)

#: ``.PARADATA_PLATFORM_COLS``
_PARADATA_PLATFORM_COLS: dict[str, tuple[str, ...]] = {
    "jspsych": (
        "success",
        "timeout",
        "failed_images",
        "failed_audio",
        "failed_video",
        "trial_index",
        "time_elapsed",
        "internal_node_id",
        "width",
        "height",
        "webaudio",
        "browser",
        "browser_version",
        "mobile",
        "os",
        "fullscreen",
        "vsync_rate",
        "webcam",
        "microphone",
        "view_history",
        "plugin_version",
    ),
    "inquisit": (
        "date",
        "time",
        "build",
        "pretrialpause",
        "posttrialpause",
        "windowcenter",
        "trialduration",
        "trialtimeout",
        "blocktimeout",
        "inwindow",
    ),
    "behaverse": ("stimulus_onset", "response_validation_time", "validation_time"),
}

#: ``.PARADATA_INQUISIT_STIM_RE``
_PARADATA_INQUISIT_STIM_RE = "^stimulus(number|vpos|hpos|onset)[0-9]+$"
#: ``.PARADATA_PSYCHOPY_RE``
_PARADATA_PSYCHOPY_RE = "[.](this(n|index|repn|trialn)|ran|started|stopped)$"
#: ``.PARADATA_PSYCHOPY_META_COLS``
_PARADATA_PSYCHOPY_META_COLS = frozenset(
    ["psychopyversion", "framerate", "expname", "date", "os", "session", "expstart"]
)


def _paradata_name(nm: Sequence[Any]) -> list[bool]:
    """Is each column name a paradata channel (from the name alone)? Port of ``.paradata_name()``."""
    x = [_pstr(n).lower() for n in nm]
    a = grepl(_PARADATA_CHANNEL_RE, x, perl=True)
    b = grepl(_QUALTRICS_TIMER_RE, x, perl=True)
    return [(aa or bb) and "response_numeric" not in xx for aa, bb, xx in zip(a, b, x, strict=True)]


def _paradata_platform_col(col_names: Sequence[Any], format: str | None) -> list[bool]:
    """A trial-level platform's own bookkeeping columns. Port of ``.paradata_platform_col()``."""
    n = len(col_names)
    if n == 0 or format is None or _na(format) or format == "":
        return [False] * n
    deny = _PARADATA_PLATFORM_COLS.get(format)
    low = [trimws(_pstr(c)).lower() for c in col_names]
    deny_l = {d.lower() for d in deny} if deny is not None else set()
    out = [lo in deny_l for lo in low] if deny is not None else [False] * n
    if format == "inquisit":
        stim = grepl(_PARADATA_INQUISIT_STIM_RE, low, perl=True)
        out = [o or s for o, s in zip(out, stim, strict=True)]
    if format == "psychopy":
        pp = grepl(_PARADATA_PSYCHOPY_RE, low, perl=True)
        out = [
            o or p or lo in _PARADATA_PSYCHOPY_META_COLS
            for o, p, lo in zip(out, pp, low, strict=True)
        ]
    return out


def _paradata_format(df: pd.DataFrame) -> str | None:
    """The trial-level platform of a data frame, if any. Port of ``.paradata_format()``."""
    from metacheck.datacheck.checks import (
        data_check_is_behaverse,
        data_check_is_inquisit,
        data_check_is_jspsych,
        data_check_is_psychopy,
    )

    if data_check_is_jspsych(df):
        return "jspsych"
    if data_check_is_inquisit(df):
        return "inquisit"
    if data_check_is_psychopy(df):
        return "psychopy"
    if data_check_is_behaverse(df):
        return "behaverse"
    return None


def _paradata_col(df: pd.DataFrame) -> list[bool]:
    """Is each column of *df* paradata rather than a measurement? Port of ``.paradata_col()``."""
    from metacheck.datacheck.checks import _qualtrics_is_display_order, _qualtrics_tag_cols

    nm = _names(df)
    if not nm:
        return []
    a = _paradata_name(nm)
    tags = _qualtrics_tag_cols(nm)
    do = _qualtrics_is_display_order(nm)
    txt = grepl("_TEXT$", nm, perl=True)
    out = [aa or not _na(t) or bool(d) or tt for aa, t, d, tt in zip(a, tags, do, txt, strict=True)]
    fmt = _paradata_format(df)
    if fmt is not None:
        plat = _paradata_platform_col(nm, fmt)
        out = [o or p for o, p in zip(out, plat, strict=True)]
    return out


#: ``.scale_is_nonanalytic_col()`` is ``.paradata_col()``
_scale_is_nonanalytic_col = _paradata_col

_MACHINERY_LABEL = "Export machinery / paradata column (not a measured variable)."


@overload
def _codebook_label_machinery(
    labels_df: pd.DataFrame, previews: Mapping[str, Any] | None
) -> pd.DataFrame: ...
@overload
def _codebook_label_machinery(labels_df: None, previews: Mapping[str, Any] | None) -> None: ...
def _codebook_label_machinery(
    labels_df: pd.DataFrame | None, previews: Mapping[str, Any] | None
) -> pd.DataFrame | None:
    """Self-label still-unlabelled export-machinery columns (so no LLM ever sees them).

    Port of ``.codebook_label_machinery()``.
    """
    if labels_df is None or len(labels_df) == 0 or not previews:
        return labels_df
    if not all(c in labels_df.columns for c in ("source_file", "column_name", "label_status")):
        return labels_df
    files = _vals(labels_df, "source_file") or []
    cols = _vals(labels_df, "column_name") or []
    status = _vals(labels_df, "label_status") or []
    out: pd.DataFrame | None = None
    for f in _unique(files):
        if f is None or f not in previews:
            continue
        df = previews[f]
        if df is None or _ncol(df) == 0:
            continue
        mask = _scale_is_nonanalytic_col(df)
        machine = {n for n, m in zip(_names(df), mask, strict=True) if m}
        if not machine:
            continue
        rows = [
            ff == f and c in machine and st == "unlabelled"
            for ff, c, st in zip(files, cols, status, strict=True)
        ]
        if not any(rows):
            continue
        if out is None:
            out = labels_df.copy()
        sel = pd.Series(rows, index=out.index)
        for col, value in (
            ("label", _MACHINERY_LABEL),
            ("label_status", "labelled"),
            ("label_method", "paradata_rule"),
        ):
            if col not in out.columns:
                out[col] = pd.Series([None] * len(out), index=out.index, dtype="string")
            out.loc[sel, col] = value
        for i, r in enumerate(rows):
            if r:
                status[i] = "labelled"
        if "codebook_variable" in out.columns:
            out.loc[sel, "codebook_variable"] = out.loc[sel, "column_name"]
    return labels_df if out is None else out


def _codebook_duplicate_name_warnings(
    previews: Mapping[str, Any] | None, min_repeat: int = 2
) -> list[str]:
    """One warning per data file whose column names repeat.

    Port of ``.codebook_duplicate_name_warnings()``.
    """
    if not previews:
        return []
    out: list[str] = []
    for f, df in previews.items():
        if df is None or _ncol(df) == 0:
            continue
        counts: dict[str, int] = {}
        for n in _names(df):
            counts[n] = counts.get(n, 0) + 1
        tab = sorted(counts, key=r_sort_key)  # table(): sorted names
        dup = [n for n in tab if counts[n] >= min_repeat]
        if not dup:
            continue
        dup = sorted(dup, key=lambda n: -counts[n])  # sort(decreasing = TRUE), stable
        ex = dup[:5]
        k = len(dup)
        worst = ", ".join(f"`{e}`×{counts[e]:d}" for e in ex)
        out.append(
            f"**Duplicated column names in `{_pstr(f)}`.** {k:d} column name{plural(k)} "
            f"appear{'s' if k == 1 else ''} more than once (worst: {worst}), so "
            f"{sum(counts[n] for n in dup):d} of the file's {_ncol(df):d} columns share a "
            "name with another. This usually means a survey loop/merge exported repeated "
            "blocks without numbering each iteration; the repeats cannot be told apart and "
            "can only be documented once. Consider re-exporting with per-iteration column "
            "names."
        )
    return out


# -----------------------------------------------------------------------------
# prefix groups
# -----------------------------------------------------------------------------


def _scale_prefix_groups(
    df: pd.DataFrame,
    min_cols: int = _SCALE_MIN_ITEMS,
    min_chars: int = _SCALE_GROUP_MIN_CHARS,
    scale_group: Sequence[tuple[Any, Any]] | Mapping[str, Any] | None = None,
    qualtrics: bool = False,
) -> dict[str, dict[str, Any]]:
    """Group a data file's columns into scale blocks by their shared leading stem.

    Port of ``.scale_prefix_groups()``: machinery columns are dropped; runs
    of adjacent columns sharing a >= *min_chars* stem and differing only by
    item number form blocks, zero-padded runs merge by alphabetic prefix,
    loop/stimulus repetitions collapse, and claimed (``.qsf`` / Qualtrics)
    stems form blocks of their own. Returns an ordered ``dict`` key ->
    ``{"prefix", "display", "columns", "derived", "totals_only",
    "n_columns", "max_item"}``.
    """
    from metacheck.datacheck.checks import _qualtrics_col_stem

    nonanalytic = _scale_is_nonanalytic_col(df)
    if any(nonanalytic):
        df = _sub_df(df, [not m for m in nonanalytic])
    all_nms = _names(df)
    if len(all_nms) < min_cols:
        return {}

    # claim: positional (R's named vector); a lookup by name reads the first
    first_pos: dict[str, int] = {}
    for j, n in enumerate(all_nms):
        first_pos.setdefault(n, j)
    claim: list[Any] = [None] * len(all_nms)
    if scale_group is not None:
        pairs = list(scale_group.items()) if isinstance(scale_group, Mapping) else list(scale_group)
        sg_first: dict[str, Any] = {}
        for nm, g in pairs:
            if nm is not None:
                sg_first.setdefault(str(nm), g)
        for nm in _unique(all_nms):
            if nm in sg_first and nm != "":
                claim[first_pos[nm]] = None if _na(sg_first[nm]) else as_character(sg_first[nm])
    elif qualtrics:
        claim = [_qualtrics_col_stem(n) for n in all_nms]
    counts: dict[str, int] = {}
    for c in claim:
        if c is not None:
            counts[c] = counts.get(c, 0) + 1
    claimed_stems = [s for s in sorted(counts, key=r_sort_key) if counts[s] >= min_cols]
    claimed = set(claimed_stems)
    claim = [c if c in claimed else None for c in claim]

    def claim_of(n: str) -> Any:
        if n == "":
            return None
        return claim[first_pos[n]]

    # Columns whose names are the same apart from one number are grouped first
    raw_num_groups = _scale_number_groups([n for n in all_nms if claim_of(n) is None], min_cols)
    num_groups: list[dict[str, Any]] = []
    for g in raw_num_groups:
        mrk = g.get("marked") or []
        if not mrk or _scale_marked_join_ok([c for c in g["cols"] if c not in set(mrk)], mrk, df):
            num_groups.append(g)
        else:
            num_groups.extend(_scale_number_groups(g["cols"], min_cols, join_marks=False))
    in_num = {c for g in num_groups for c in g["cols"]}

    nms = [n for n in all_nms if claim_of(n) is None and n not in in_num]

    # pass 1: maximal runs of adjacent columns sharing a stem
    runs: list[dict[str, Any]] = []
    run_cols: list[str] = []
    run_stem = ""

    def push_run() -> None:
        if run_cols:
            runs.append({"cols": list(run_cols), "stem": run_stem})

    for nm in nms:
        if nm == "":
            push_run()
            run_cols, run_stem = [], ""
            continue
        if not run_cols:
            run_cols, run_stem = [nm], nm
            continue
        stem = _scale_shared_stem(run_stem, nm)
        same_word = _scale_same_number_run(run_cols[-1], nm)
        if len(stem) >= min_chars and same_word:
            run_cols.append(nm)
            run_stem = stem
        else:
            push_run()
            run_cols, run_stem = [nm], nm
    push_run()

    # pass 2: merge adjacent runs sharing an alphabetic prefix (zero padding)
    merged: list[dict[str, Any]] = []
    for r in runs:
        ap = _scale_alpha_prefix(r["cols"][0])
        if merged:
            last = merged[-1]
            if ap != "" and ap == last["ap"]:
                last["cols"] = last["cols"] + r["cols"]
                continue
        merged.append({"cols": r["cols"], "stem": r["stem"], "ap": ap})

    # Groups by number join here, in the order of their first column
    if num_groups:
        merged = [*merged, *num_groups]
        merged.sort(key=lambda m: first_pos[m["cols"][0]])

    # pass 2.5: collapse loop / stimulus repetitions
    if len(merged) > 1:
        bases = [_scale_loop_base(m["stem"]) for m in merged]
        collapsed: list[dict[str, Any]] = []
        for b in _unique(bases):
            grp = [m for m, bb in zip(merged, bases, strict=True) if bb == b]
            shortened = any(len(b) < len(m["stem"] or "") for m in grp)
            if len(grp) >= 2 and shortened:
                cols = [c for m in grp for c in m["cols"]]
                disp = grp[0]["cols"][0][: len(b)].upper()
                collapsed.append({"cols": cols, "stem": disp, "ap": _scale_alpha_prefix(disp)})
            else:
                collapsed.extend(grp)
        merged = collapsed

    out: dict[str, dict[str, Any]] = {}

    def emit(
        cols: list[str],
        stem: str,
        min_stem: int = min_chars,
        marked: Sequence[str] = (),
    ) -> None:
        if len(cols) < min_cols or len(stem) < min_stem:
            return
        if not ("A" <= stem[:1] <= "Z" or "a" <= stem[:1] <= "z"):
            return
        if sum(1 for ch in stem if "A" <= ch <= "Z" or "a" <= ch <= "z") < 2:
            return
        split = _scale_split_items(cols, df, min_items=min_cols, marked=marked)
        items = split["items"]
        if len(items) < min_cols:
            return
        n_lead = len(sub("^([A-Za-z]+).*$", "\\1", stem))
        totals_only = bool(split["totals_only"]) and n_lead >= 3
        parts = [items] if totals_only else _scale_split_by_correlation(items, df)
        for p_idx, items_p in enumerate(parts):
            numbered = [c for c, g in zip(items_p, grepl("[0-9]+$", items_p), strict=True) if g]
            nums = (
                [_as_integer_str(x) for x in sub(".*?([0-9]+)$", "\\1", numbered)]
                if numbered
                else []
            )
            if nums:
                present = [x for x in nums if x is not None]
                max_item: Any = max(present) if present else -math.inf
            else:
                max_item = None
            key = (stem or "").lower()
            base = key
            i = 2
            while key in out:
                key = f"{base}#{i}"
                i += 1
            out[key] = {
                "prefix": base,
                "display": stem,
                "columns": items_p,
                "derived": split["derived"] if p_idx == 0 else [],
                "totals_only": totals_only,
                "n_columns": len(items_p),
                "max_item": max_item,
            }

    for m in merged:
        ap = m["ap"]
        if m.get("by_number") is True:
            emit(m["cols"], m["stem"], min_stem=2, marked=m.get("marked") or ())
        elif ap != "" and len(ap) >= 2 and all("a" <= ch <= "z" or "A" <= ch <= "Z" for ch in ap):
            stem = m["cols"][0][: len(ap)].upper()
            emit(m["cols"], stem, min_stem=2)
        else:
            emit(m["cols"], m["stem"])

    for stem in claimed_stems:
        cols = [n for n in all_nms if claim_of(n) is not None and claim_of(n) == stem]
        emit(cols, stem, min_stem=2)
    return out


# -----------------------------------------------------------------------------
# manuscript sentences and the text-only scale tier
# -----------------------------------------------------------------------------


def _scale_prefix_sentences(paper: Any, prefixes: Sequence[Any], max_sent: int = 40) -> list[str]:
    """Paper sentences mentioning an abbreviation as a whole word.

    Port of ``.scale_prefix_sentences()``.
    """
    if not _has_text(paper):
        return []
    pfx = _unique(p for p in prefixes if _na(p) or p != "")
    if not pfx:
        return []
    pats = [f"\\b{_esc(_pstr(p))}\\b" for p in pfx]
    s = _sentences(_text_search(paper, pats, perl=True))
    return [x for x in s if x is not None][:max_sent]


#: ``.SCALE_SIGNAL_WORDS``
_SCALE_SIGNAL_WORDS = (
    "scale",
    "scales",
    "subscale",
    "subscales",
    "questionnaire",
    "questionnaires",
    "inventory",
    "inventories",
    "measure",
    "measures",
    "instrument",
    "instruments",
    "test",
    "battery",
    "index",
    "items",
    "item",
)


def _scale_description_sentences(paper: Any, max_sent: int = 60) -> list[str]:
    """Paper sentences containing a scale-signalling word. Port of ``.scale_description_sentences()``."""
    if not _has_text(paper):
        return []
    signal = "\\b(" + "|".join(_SCALE_SIGNAL_WORDS) + ")\\b"
    s = _sentences(_text_search(paper, signal, perl=True))
    return [x for x in s if x is not None][:max_sent]


_TEXT_SCALES_PROMPT = " ".join(
    [
        "You are given sentences from a research paper. List every psychometric",
        "instrument (scale, questionnaire, inventory, test) that the AUTHORS",
        "ADMINISTERED TO PARTICIPANTS in this study.",
        "GUIDANCE:",
        "(1) Instrument names are FREQUENTLY written in Capitalised Words, often",
        "defined once as 'Full Name of Scale (ABBR)', and a parenthetical ALL-CAPS",
        "acronym is a strong signal. But capitalisation is NOT required: an instrument",
        "named in lower case ('the grit scale', 'a life-orientation test') or",
        "described without a formal proper name ('a seven-item measure of perceived",
        "stress') still counts. Judge from meaning, not capitalisation. Return each",
        "distinct instrument once, using the fullest name the text gives it.",
        "(2) An author-year citation ('Gentile et al., 2013') is the REFERENCE for a",
        "scale, NOT its name. Never return an author name as the scale_name.",
        "(3) Prefer instruments the authors ADMINISTERED TO PARTICIPANTS in this",
        "study. When it is unclear whether an instrument was administered here or",
        "only cited from prior work, INCLUDE it and mark confidence 'low'. Recall",
        "matters more than precision: it is better to list a scale that turns out not",
        "to have been administered than to miss one that was.",
        "(4) Use 'administered' to record whether the text shows the authors gave this",
        "instrument to their own participants: 'yes', 'unclear', or 'no'.",
    ]
)


def _scale_llm_find() -> bool:
    """Whether the LLM steps that FIND scales are enabled (currently blocked).

    Port of ``R/mod-codebook_check.R::.scale_llm_find()``: returns ``False``
    regardless of :func:`llm_use` or the module's ``llm`` argument. Naming the
    scales found by rules (:func:`_scale_names_llm`) is NOT blocked.
    """
    return False


def _identify_scales_text_llm(
    paper: Any, model: Any = None, params: Mapping[str, Any] | None = None
) -> pd.DataFrame | None:
    """Instruments the manuscript describes, named by an LLM from its sentences.

    Port of ``.identify_scales_text_llm()``: ``None`` without an LLM or a
    single paper; otherwise ``scale_name``, ``acronym``, ``n_items``,
    ``administered`` and ``confidence`` (one row per distinct name).
    """
    from metacheck.llm.types import type_array, type_object, type_string

    # BLOCKED: this LLM step does not add enough to run it currently, see _scale_llm_find()
    if not _scale_llm_find() or not _is_paper(paper):
        return None
    sents = _scale_description_sentences(paper, max_sent=30)
    if not sents:
        return None
    type_spec = type_object(
        scales=type_array(
            type_object(
                scale_name=type_string(
                    "Full name of the instrument, exactly as capitalised in the text."
                ),
                acronym=type_string("Its acronym as given in the text, or empty."),
                n_items=type_string("Number of items if stated, else empty."),
                administered=type_string(
                    "Did the authors administer this to their own participants? yes, unclear, or no."
                ),
                confidence=type_string("high, medium, or low."),
            )
        )
    )
    resp = _llm_try(
        text=pd.DataFrame({"text": ["\n".join(f"- {s}" for s in sents)]}),
        text_col="text",
        system_prompt=_TEXT_SCALES_PROMPT,
        type=type_spec,
        model=_resolve_model(model),
        params=dict(params or {}),
        phase="Identifying scales in the manuscript",
    )
    resp = _strip(resp, "scales")
    if not isinstance(resp, pd.DataFrame) or len(resp) == 0 or "scale_name" not in resp.columns:
        return None
    keep = [
        c
        for c in ("scale_name", "acronym", "n_items", "administered", "confidence")
        if c in resp.columns
    ]
    resp = resp.loc[:, keep].reset_index(drop=True)
    names = [None if _na(v) else trimws(as_character(v)) for v in resp["scale_name"].tolist()]
    resp["scale_name"] = pd.Series(names, dtype="string")
    rows = [i for i, n in enumerate(names) if n is None or n != ""]
    resp = resp.iloc[rows].reset_index(drop=True)
    seen: set[Any] = set()
    first: list[int] = []
    for i, n in enumerate(resp["scale_name"].tolist()):
        k = None if _na(n) else n.lower()
        if k not in seen:
            seen.add(k)
            first.append(i)
    resp = resp.iloc[first].reset_index(drop=True)
    if len(resp) == 0:
        return None
    return resp


def _cell(ts: pd.DataFrame, col: str, i: int) -> Any:
    """``ts$col[i] %||% ""``: ``""`` for an absent column, ``None`` for NA."""
    if col not in ts.columns:
        return ""
    v = ts[col].iloc[i]
    return None if _na(v) else v


def _scale_text_report(text_scales: pd.DataFrame | None, matched: Sequence[Any] = ()) -> list[str]:
    """The "Scales in the manuscript" report section. Port of ``.scale_text_report()``."""
    if text_scales is None or len(text_scales) == 0:
        return []
    # a missing (NA) name, acronym or item count is simply absent (R's
    # nzchar(NA) is TRUE, so it listed "**NA**", "(NA; NA items)" and matched
    # the acronym "NA"); acronyms are matched literally as whole words (R pastes
    # them into a regex, so "C++" or "(X" stops the module)
    names = text_scales["scale_name"].tolist()
    keep = [i for i, n in enumerate(names) if not _na(n) and trimws(_pstr(n)) != ""]
    ts = text_scales.iloc[keep].reset_index(drop=True)
    if len(ts) == 0:
        return []

    def present(v: Any) -> str | None:
        return None if v is None or trimws(_pstr(v)) == "" else trimws(_pstr(v))

    if len(matched):
        m = [_pstr(x).lower() for x in matched if not _na(x)]
        m_set = set(m)
        hit_rows = []
        for i in range(len(ts)):
            name_hit = _pstr(_cell(ts, "scale_name", i)).lower() in m_set
            a = present(_cell(ts, "acronym", i))
            acr_hit = a is not None and any(
                re.search(r"(?<!\w)" + re.escape(a.lower()) + r"(?!\w)", x) for x in m
            )
            hit_rows.append(name_hit or acr_hit)
        ts = ts.iloc[[i for i, h in enumerate(hit_rows) if not h]].reset_index(drop=True)
    if len(ts) == 0:
        return []
    lines = []
    for i in range(len(ts)):
        bits = []
        acr = present(_cell(ts, "acronym", i))
        if acr is not None:
            bits.append(acr)
        nit = present(_cell(ts, "n_items", i))
        if nit is not None:
            bits.append(f"{nit} items")
        adm = _cell(ts, "administered", i)
        if adm is not None and trimws(_pstr(adm)).lower() == "unclear":
            bits.append("possibly not administered here")
        extra = f" ({'; '.join(bits)})" if bits else ""
        lines.append(f"- **{_pstr(_cell(ts, 'scale_name', i))}**{extra}")
    n = len(ts)
    return [
        "#### Scales in the manuscript",
        f"The manuscript describes {n:d} instrument{plural(n)} whose item-level data we could "
        "not find. De-identified item-level responses are far more valuable to "
        "share than total scores: they let others check the scoring, the "
        "reverse-coding, and the reliability, and let the items be reused. "
        "Consider sharing the raw item responses for:",
        *lines,
        "(Detected from the manuscript text; an instrument mentioned only in "
        "passing may be listed here in error.)",
    ]


# -----------------------------------------------------------------------------
# stage 1: prefix groups named from the manuscript (one LLM call per file)
# -----------------------------------------------------------------------------

_PREFIX_PROMPT = " ".join(
    [
        "A dataset's columns are grouped by a leading abbreviation; each group is",
        "likely one questionnaire/scale. You are given, for each group, its",
        "abbreviation, how many columns it has, the highest item number, and (if any)",
        "the item wording; plus sentences from the paper (some mention the group's",
        "abbreviation, others describe an instrument), and an optional list of known",
        "instruments. For EACH group, give the instrument the abbreviation stands",
        "for, taken from the paper sentences.",
        "GUIDANCE:",
        "(1) A scale/questionnaire/test is almost always referred to by a proper name",
        "in Capitalised Words, e.g. 'Anthropomorphism Questionnaire', 'Teleological",
        "Beliefs Scale', 'Centrality of Religiosity Scale' — often defined once as",
        "'Full Name of Scale (ABBR)'. Return that Capitalised name, not a lowercase",
        "paraphrase.",
        "(2) An author-year citation like 'Neave et al., 2015' or 'Huber & Huber,",
        "2012' is the REFERENCE for a scale, NOT the scale's name. Never return an",
        "author name as the scale_name.",
        "(3) Use the counts to match: a group's column count (and highest item",
        "number) should line up with a count stated in the text (e.g. 'the AQ",
        "contains 20 items', or 'the scale has 98 statements across six categories of",
        "14, 14, 25, 10, 25, and 10'). Prefer the instrument whose stated size matches",
        "the group's size, even if the abbreviation differs from the column prefix.",
        "(4) If the text does not identify the group, return an empty scale_name for",
        "it — do NOT guess and do NOT force a known instrument. Return one entry per",
        "group.",
    ]
)

_NOT_A_NAME = frozenset(["unknown", "unclear", "na", "none"])


def _max_item_str(x: Any) -> str:
    """``as.character(max_item)`` (integer or ``-Inf``)."""
    if isinstance(x, float) and math.isinf(x):
        return "Inf" if x > 0 else "-Inf"
    return str(int(x))


def _identify_scales_prefix_llm(
    previews: Mapping[str, Any] | None,
    labels_df: pd.DataFrame | None,
    paper: Any,
    model: Any = None,
    params: Mapping[str, Any] | None = None,
    max_calls: int = 40,
) -> pd.DataFrame | None:
    """Every prefix group of every data file, named from the manuscript when an LLM is on.

    Port of ``.identify_scales_prefix_llm()``: one row per group
    (``source_file``, ``prefix``, ``scale``, ``confidence``,
    ``scale_source``, ``n_columns``, ``max_item``, ``totals_only``,
    ``columns``); unnamed groups are kept. ``attrs["llm_model"]`` names the
    model. ``None`` when no file has a group.
    """
    from metacheck.llm.types import type_array, type_object, type_string

    if not previews:
        return None
    wording = _Wording(labels_df)
    have_keys = labels_df is not None and all(
        c in labels_df.columns for c in ("source_file", "column_name")
    )
    # sentences come from the paper owning each file (on a paper list R built
    # this lookup but then required `paper` itself to be one paper, so it sent
    # no manuscript sentences at all)
    pff = _PaperForFile(paper, labels_df)

    def wording_of(file: Any, cols: Sequence[Any]) -> list[Any]:
        if not have_keys:
            return []
        idx = wording.rows(file, cols)
        if not idx:
            return []
        return _unique(w for w in wording.parts(idx) if _ok(w))

    type_spec = type_object(
        scales=type_array(
            type_object(
                prefix=type_string("The column-name abbreviation, exactly as given."),
                scale_name=type_string(
                    "The instrument this abbreviation stands for, named or clearly described in the provided sentences (e.g. 'Breakup Distress Scale'). Empty if the text does not identify it."
                ),
                confidence=type_string("high, medium, or low."),
            )
        )
    )

    from metacheck.archives._parallel import map_ordered
    from metacheck.llm.core import _llm_workers

    rows: list[dict[str, Any]] = []
    model_used: str | None = None
    n_calls = 0
    sg_index = _scale_group_index(labels_df)
    entries: list[tuple[str, dict[str, Any], str | None]] = []
    # BLOCKED: this LLM step does not add enough to run it currently, see _scale_llm_find();
    # the groups of columns are made as before, without the model's names
    use_llm = _scale_llm_find()
    for file, df in previews.items():
        if df is None or _ncol(df) == 0:
            continue
        sga = _scale_group_args(df, file, labels_df, sg_index)
        groups = _scale_prefix_groups(
            df, scale_group=sga["scale_group"], qualtrics=sga["qualtrics"]
        )
        if not groups:
            continue
        prompt: str | None = None
        if use_llm and n_calls < max_calls:
            n_calls += 1
            prompt = _prefix_llm_text(file, groups, pff(file), wording_of)
        entries.append((file, groups, prompt))

    resolved_model = _resolve_model(model)
    prm = dict(params or {})

    def _ask_prefix(prompt: str) -> Any:
        return _strip(
            _llm_try(
                text=pd.DataFrame({"text": [prompt]}),
                text_col="text",
                system_prompt=_PREFIX_PROMPT,
                type=type_spec,
                model=resolved_model,
                params=dict(prm),
                phase="Matching scales to text",
            ),
            "scales",
        )

    call_indices = [idx for idx, (_, _, prompt) in enumerate(entries) if prompt is not None]
    resp_by_idx: dict[int, Any] = {}
    if call_indices:
        prompts = [entries[idx][2] for idx in call_indices]
        w = _llm_workers(resolved_model)
        asked = (
            map_ordered(
                _ask_prefix,
                [p for p in prompts if p is not None],
                workers=min(w, len(call_indices)),
            )
            if w > 1 and len(call_indices) > 1
            else [_ask_prefix(p) for p in prompts if p is not None]
        )
        resp_by_idx = dict(zip(call_indices, asked, strict=True))

    for idx, (file, groups, _) in enumerate(entries):
        resp = resp_by_idx.get(idx)
        if isinstance(resp, pd.DataFrame) and model_used is None:
            model_used = _resp_model(resp)

        named: dict[str, Any] = dict.fromkeys(groups)
        conf: dict[str, Any] = dict.fromkeys(groups)
        if isinstance(resp, pd.DataFrame) and len(resp) and "prefix" in resp.columns:
            rk = [
                None if _na(v) else trimws(as_character(v)).lower() for v in resp["prefix"].tolist()
            ]
            sn_col = _vals(resp, "scale_name")
            cf_col = _vals(resp, "confidence")
            for k in groups:
                j = [i for i, r in enumerate(rk) if r is not None and r == k]
                if not j:
                    continue
                sn = "" if sn_col is None else sn_col[j[0]]
                sn = None if _na(sn) else trimws(as_character(sn))
                if sn is not None and sn != "" and sn.lower() not in _NOT_A_NAME:
                    named[k] = sn
                    cf = "medium" if cf_col is None else cf_col[j[0]]
                    cf = None if _na(cf) else trimws(as_character(cf)).lower()
                    conf[k] = cf if cf in ("high", "medium", "low") else "medium"

        for k, gg in groups.items():
            rows.append(
                {
                    "source_file": file,
                    "prefix": gg["display"],
                    "scale": named[k],
                    "confidence": conf[k],
                    "scale_source": "manuscript" if named[k] is not None else None,
                    "n_columns": gg["n_columns"],
                    "max_item": gg["max_item"],
                    "totals_only": bool(gg["totals_only"]),
                    "columns": list(gg["columns"]),
                }
            )
        # (no early stop at the call cap: every file's groups are listed, named
        # or not; R breaks here even with the LLM off, so codebook_max_calls = 0
        # ended the inventory after the first file with groups)

    if not rows:
        return None
    res = pd.DataFrame(
        {
            "source_file": pd.Series([r["source_file"] for r in rows], dtype="string"),
            "prefix": pd.Series([r["prefix"] for r in rows], dtype="string"),
            "scale": pd.Series([r["scale"] for r in rows], dtype="string"),
            "confidence": pd.Series([r["confidence"] for r in rows], dtype="string"),
            "scale_source": pd.Series([r["scale_source"] for r in rows], dtype="string"),
            "n_columns": pd.Series([r["n_columns"] for r in rows], dtype="Int64"),
            "max_item": pd.Series([r["max_item"] for r in rows], dtype=object),
            "totals_only": pd.Series([r["totals_only"] for r in rows], dtype="boolean"),
            "columns": pd.Series([r["columns"] for r in rows], dtype=object),
        }
    )
    res.attrs["llm_model"] = model_used
    return res


def _prefix_llm_text(
    file: Any,
    groups: Mapping[str, Mapping[str, Any]],
    paper: Any,
    wording_of: Callable[[Any, Sequence[Any]], list[Any]],
) -> str:
    """The text sent to the stage-1 LLM for one data file."""
    prefixes = [g["display"] for g in groups.values()]
    sents = (
        _unique([*_scale_prefix_sentences(paper, prefixes), *_scale_description_sentences(paper)])
        if _is_paper(paper)
        else []
    )
    d = _scale_dictionary()
    acr = _vals(d, "acronym") or []
    dnames = _vals(d, "name") or []
    up_pfx = {None if p is None else p.upper() for p in prefixes}
    hints_rows = [
        (a, n)
        for a, n in zip(acr, dnames, strict=True)
        if _ok(a) and gsub("[^A-Za-z0-9]", "", a).upper() in up_pfx
    ]
    hints = "; ".join(f"{_pstr(a)} = {_pstr(n)}" for a, n in hints_rows)
    grp_txt = []
    for gg in groups.values():
        wd = wording_of(file, gg["columns"])
        mi = gg["max_item"]
        grp_txt.append(
            f"- {gg['display']}: {gg['n_columns']:d} columns, highest item number "
            f"{'unknown' if mi is None else _max_item_str(mi)}"
            + (f"; item wording: {' | '.join(_pstr(w) for w in wd[:6])}" if wd else "")
        )
    sents = sents[:60]
    return (
        "Column groups in this data file:\n"
        + "\n".join(grp_txt)
        + (
            "\n\nSentences from the paper (abbreviation mentions and instrument descriptions):\n"
            + "\n".join(f"- {s}" for s in sents)
            if sents
            else "\n\n(No relevant paper sentences found.)"
        )
        + (f"\n\nKnown instruments (hints only, confirm from the text): {hints}" if hints else "")
    )


# -----------------------------------------------------------------------------
# OpenScales OSD export
# -----------------------------------------------------------------------------


class OsdDefinition(dict):  # type: ignore[type-arg]
    """An OpenScales OSD object (R list) with R's attributes in :attr:`attrs`.

    ``attrs`` holds ``code``, ``orphan_total``, ``scale``, ``dedup_key``,
    and (for occasion views) ``occasion`` and ``osd``.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.attrs: dict[str, Any] = {}


def _decoded_names(vl: Any) -> list[Any] | None:
    """``names()`` of a decoded value-label set (``None`` for an unnamed array)."""
    if isinstance(vl, Mapping):
        return list(vl.keys())
    if isinstance(vl, pd.Series):
        return list(vl.index)
    return None


def _decoded_values(vl: Any) -> list[Any]:
    if isinstance(vl, Mapping):
        return list(vl.values())
    if isinstance(vl, pd.Series):
        return vl.tolist()
    return list(vl)


_COLUMN_NAMES_PROVENANCE = (
    "Named from the words its column names begin with: what the items measure, "
    "NOT a recognised instrument, and not checked against the paper."
)


@functools.cache
def _scale_ref_data_cb() -> dict[str, Any]:
    """OpenScales item-level reference datasets, falling back to ``scale_items.py``."""
    from metacheck.datacheck.columns import _scale_ref_data

    d = _scale_ref_data()
    if d.get("meta") is not None:
        return d
    from metacheck.datacheck.scale_items import scale_items, scale_meta, scale_scoring

    return {"meta": scale_meta(), "items": scale_items(), "scoring": scale_scoring()}


def _scale_ref_code_cb(scale: Any, dict_df: Any) -> str | None:
    """OpenScales reference code for a dictionary scale, with ``scale_items.py`` fallback."""
    from metacheck.datacheck.columns import _dict_rows, _scale_ref_code

    code = _scale_ref_code(scale, dict_df)
    if code is not None:
        return code
    if scale is None or isinstance(scale, list | tuple) or _na(scale) or _pstr(scale) == "":
        return None
    rows = _dict_rows(dict_df, scale)
    if not rows or dict_df is None or "code" not in dict_df:
        return None
    raw_code = dict_df["code"].iloc[rows[0]]
    if _na(raw_code) or str(raw_code) == "":
        return None
    ref = _scale_ref_data_cb().get("meta")
    if ref is None or str(raw_code) not in set(ref["code"].dropna().astype(str).tolist()):
        return None
    return str(raw_code)


def _scale_reference_cb(code: Any) -> dict[str, Any] | None:
    """Registry record, items and scoring for *code*, with ``scale_items.py`` fallback."""
    from metacheck.datacheck.columns import _scale_reference

    ref = _scale_reference(code)
    if ref is not None:
        return ref
    if code is None or isinstance(code, list | tuple) or _na(code) or str(code) == "":
        return None
    d = _scale_ref_data_cb()
    meta, items, scoring = d.get("meta"), d.get("items"), d.get("scoring")
    if meta is None or items is None:
        return None
    code_s = str(code)
    m = meta[meta["code"].astype(str) == code_s]
    if len(m) == 0:
        return None
    its = items[items["code"].astype(str) == code_s]
    if len(its) == 0:
        return None
    sc = scoring[scoring["code"].astype(str) == code_s] if scoring is not None else None
    return {"meta": m.iloc[:1], "items": its, "scoring": sc}


def _osd_code_and_provenance_cb(
    scale: Any, prefix: Any, scale_source: Any, dict_df: Any
) -> dict[str, Any]:
    """``_osd_code_and_provenance()`` with ``column_names`` provenance and OpenScales ``ref_code``."""
    from metacheck.datacheck.columns import _osd_code_and_provenance

    cp = dict(_osd_code_and_provenance(scale, prefix, scale_source, dict_df))
    if cp.get("source") == "dictionary" and cp.get("ref_code") is None:
        cp["ref_code"] = _scale_ref_code_cb(scale, dict_df)
    elif scale_source == "column_names" and cp.get("source") != "dictionary":
        cp["source"] = "column_names"
        cp["ref_code"] = None
        cp["provenance"] = _COLUMN_NAMES_PROVENANCE
    return cp


class _LikertLookup:
    """The indexes :func:`_osd_likert_options` searches, built once per run."""

    def __init__(self, columns_df: pd.DataFrame | None, labels_df: pd.DataFrame | None) -> None:
        self.lk: dict[str, int] | None = None
        if (
            labels_df is not None
            and len(labels_df) > 0
            and all(c in labels_df.columns for c in ("source_file", "column_name"))
            and "value_labels" in labels_df.columns
        ):
            self.lk = {}
            files = _vals(labels_df, "source_file") or []
            cols = _vals(labels_df, "column_name") or []
            for i, (f, c) in enumerate(zip(files, cols, strict=True)):
                self.lk.setdefault(_key(f, c), i)
            self.vls = _vals(labels_df, "value_labels") or []
            self.mvs = _vals(labels_df, "missing_values")
        self.ck: dict[str, list[int]] | None = None
        if (
            columns_df is not None
            and len(columns_df) > 0
            and all(c in columns_df.columns for c in ("source_file", "column_name", "min", "max"))
        ):
            self.ck = {}
            files = _vals(columns_df, "source_file") or []
            cols = _vals(columns_df, "column_name") or []
            for i, (f, c) in enumerate(zip(files, cols, strict=True)):
                self.ck.setdefault(_key(f, c), []).append(i)
            self.mins = _vals(columns_df, "min") or []
            self.maxs = _vals(columns_df, "max") or []

    def __call__(self, cols: Sequence[Any], source_file: Any) -> dict[str, Any]:
        from metacheck.datacheck.columns import _decode_value_labels
        from metacheck.fair.metadata import _FAIR_repo_decode_missing

        def likert_range(lo: float, hi: float) -> bool:
            return (
                math.isfinite(lo)
                and math.isfinite(hi)
                and hi > lo
                and float(lo).is_integer()
                and float(hi).is_integer()
                and (hi - lo) <= 12
            )

        def options_of(
            lo: float, hi: float, labelled: Mapping[int, str] | None = None
        ) -> dict[str, Any]:
            lo_i = int(lo)
            hi_i = int(hi)
            points = hi_i - lo_i + 1
            labels: list[str | None] = [None] * points
            text: dict[str, str] = {}
            for code_i, lbl in (labelled or {}).items():
                k = code_i - lo_i + 1
                key = f"likert_{k}"
                labels[k - 1] = key
                text[key] = lbl
            opts: dict[str, Any] = {
                "points": points,
                "min": lo_i,
                "max": hi_i,
                "labels": labels,
            }
            if text and len(text) < points:
                opts["show_numbers"] = "labeled_only"
            return {"options": opts, "text": text}

        want = [_key(source_file, c) for c in cols]
        if self.lk is not None:
            for w in want:
                i = self.lk.get(w)
                if i is None:
                    continue
                vl = _decode_value_labels(self.vls[i])
                if vl is None or len(vl) == 0:
                    continue
                names = _decoded_names(vl)
                if names is None:
                    continue
                values = _decoded_values(vl)
                # the missing-value codes, written with reasons ({"99":"Refused"}) or
                # as a bare list (["99"], a codebook's or SPSS's codes without labels)
                miss_pairs = _FAIR_repo_decode_missing(
                    self.mvs[i] if self.mvs is not None else None
                )
                miss_names = {k for k, _ in (miss_pairs or ())}
                miss_nums = {
                    mf for k in miss_names if (mf := as_float(k)) is not None and math.isfinite(mf)
                }
                codes: list[int] = []
                vals: list[str] = []
                seen_codes: set[int] = set()
                for nm, val in zip(names, values, strict=True):
                    cf = as_float(nm)
                    if nm in miss_names or (
                        cf is not None and math.isfinite(cf) and cf in miss_nums
                    ):
                        continue
                    if cf is None or not math.isfinite(cf) or not float(cf).is_integer():
                        continue
                    ci = int(cf)
                    if ci in seen_codes:
                        continue
                    seen_codes.add(ci)
                    codes.append(ci)
                    vals.append("" if _na(val) else str(as_character(val)))
                if len(codes) >= 2 and likert_range(float(min(codes)), float(max(codes))):
                    o = options_of(
                        float(min(codes)),
                        float(max(codes)),
                        dict(zip(codes, vals, strict=True)),
                    )
                    return {"options": o["options"], "text": o["text"], "source": "codebook"}

        obs_range: dict[str, float] | None = None
        if self.ck is not None:
            idx = sorted({i for w in set(want) for i in self.ck.get(w, ())})
            if idx:
                mn_v = [
                    f for i in idx if (f := as_float(self.mins[i])) is not None and math.isfinite(f)
                ]
                mx_v = [
                    f for i in idx if (f := as_float(self.maxs[i])) is not None and math.isfinite(f)
                ]
                mn = statistics.median(mn_v) if mn_v else math.nan
                mx = statistics.median(mx_v) if mx_v else math.nan
                if likert_range(mn, mx):
                    o = options_of(mn, mx)
                    return {"options": o["options"], "text": {}, "source": "observed"}
                if math.isfinite(mn) and math.isfinite(mx) and mx > mn:
                    obs_range = {"min": mn, "max": mx}
        return {"options": None, "text": {}, "source": None, "range": obs_range}


def _osd_likert_options(
    cols: Sequence[Any],
    source_file: Any,
    columns_df: pd.DataFrame | None,
    labels_df: pd.DataFrame | None,
) -> dict[str, Any]:
    """Response scale of a block in OSD 1.1.0 form, codebook first, else observed min/max.

    Port of ``.osd_likert_options()``: returns ``{"options", "text", "source", "range"}``.
    """
    return _LikertLookup(columns_df, labels_df)(cols, source_file)


_TOTAL_NOTE = (
    "Detected as the total/average score for this scale, but no item-level columns "
    "were found. The individual items may not be shared, or are labelled differently. "
    "Consider sharing item-level data or labelling items clearly so the scale can be verified."
)


def _scales_to_osd(
    scale_groups: pd.DataFrame | None,
    columns_df: pd.DataFrame | None = None,
    labels_df: pd.DataFrame | None = None,
    dict_df: pd.DataFrame | None = None,
) -> list[OsdDefinition]:
    """The scale-group inventory in the OpenScales OSD 1.1.0 structure.

    Port of ``.scales_to_osd()``: one object per (file, group), with
    ``osd_version = "1.1.0"``, full-range ``likert_options`` keyed into
    ``translations["default"]``, ``vas``/``short`` item types, reference
    instrument scoring when matched, and top-level ``_metacheck`` provenance.
    Same-scale objects from several files are merged (:func:`_osd_dedup_by_source`).
    """
    from metacheck.datacheck.columns import _osd_safe_code, _scale_match_items
    from metacheck.datacheck.scale_names import _scale_items_scored_correct

    if scale_groups is None or len(scale_groups) == 0:
        return []
    if dict_df is None:
        dict_df = _scale_dictionary()
    have_lbl = (
        labels_df is not None
        and len(labels_df) > 0
        and all(c in labels_df.columns for c in ("source_file", "column_name"))
    )
    lbl_index: dict[str, int] = {}
    if have_lbl:
        for i, (f, c) in enumerate(
            zip(
                _vals(labels_df, "source_file") or [],
                _vals(labels_df, "column_name") or [],
                strict=True,
            )
        ):
            lbl_index.setdefault(_key(f, c), i)
    lbl_label = _vals(labels_df, "label") if have_lbl else None
    lbl_question = _vals(labels_df, "question") if have_lbl else None

    def label_of(file: Any, col: Any) -> Any:
        if not lbl_index:
            return None
        i = lbl_index.get(_key(file, col))
        if i is None:
            return None
        w = lbl_label[i] if lbl_label is not None else None
        if _ok(w):
            return w
        if lbl_question is not None and _ok(lbl_question[i]):
            return lbl_question[i]
        return None

    likert = _LikertLookup(columns_df, labels_df)
    n = len(scale_groups)
    g_scale = _vals(scale_groups, "scale") or [None] * n
    g_tot = _vals(scale_groups, "totals_only")
    tot_col = (
        [bool(t) if t is not None else False for t in g_tot] if g_tot is not None else [False] * n
    )
    has_items_for = set(
        _unique(s.lower() for s, t in zip(g_scale, tot_col, strict=True) if _ok(s) and not t)
    )
    g_file = _vals(scale_groups, "source_file") or [None] * n
    g_prefix = _vals(scale_groups, "prefix") or [None] * n
    g_source = _vals(scale_groups, "scale_source") or [None] * n
    g_conf = _vals(scale_groups, "confidence") or [None] * n
    g_ncol = _vals(scale_groups, "n_columns") or [None] * n
    g_max = _vals(scale_groups, "max_item") or [None] * n
    g_cols = scale_groups["columns"].tolist()
    g_ev = scale_groups["evidence"].tolist() if "evidence" in scale_groups.columns else None
    g_rule_p = _vals(scale_groups, "rule_p")
    g_rule_sources = _vals(scale_groups, "rule_sources")

    out: list[OsdDefinition] = []
    for i in range(n):
        cols = [str(c) for c in (g_cols[i] or [])]
        file = g_file[i]
        scale = g_scale[i]
        named = _ok(scale)
        totals_only = g_tot is not None and bool(g_tot[i])
        redundant_total = totals_only and named and scale.lower() in has_items_for
        # A group without a name is recorded as unnamed, whatever its answers
        # (0/1, -3 to 3, a 1 to 5 scale): which groups are scales the selection
        # rule decided (.scale_groups_by_rule()).
        eff_source = g_source[i] if named else "unnamed_block"
        cp = _osd_code_and_provenance_cb(scale, g_prefix[i], eff_source, dict_df)
        wording = {c: label_of(file, c) for c in cols}
        documented = {c: _ok(w) for c, w in wording.items()}
        translations_en = {c: str(wording[c]) for c in cols if documented[c]}

        lopts = likert(cols, file)
        lik = lopts["options"]
        lopts_text: dict[str, str] = dict(lopts["text"])
        if lopts_text and (set(lopts_text) & set(cols)):
            old_keys = set(lopts_text)
            if lik is not None and isinstance(lik.get("labels"), list):
                lik = {
                    **lik,
                    "labels": [
                        None if k is None else (f"answer_{k}" if k in old_keys else k)
                        for k in lik["labels"]
                    ],
                }
            lopts_text = {f"answer_{k}": v for k, v in lopts_text.items()}

        code = cp["ref_code"] if _ok(cp.get("ref_code")) else cp["code"]
        scale_info: dict[str, Any] = {"name": scale if named else "", "code": code}
        if g_prefix[i] is not None:
            scale_info["abbreviation"] = g_prefix[i]

        reference = _scale_reference_cb(cp["ref_code"])
        ref_match = _scale_match_items(wording, reference)
        definition: dict[str, Any] = {"scale_info": scale_info, "likert_options": lik}

        obs_range = lopts.get("range")
        items = []
        for c in cols:
            it_type = "likert" if lik is not None else ("vas" if obs_range is not None else "short")
            it: dict[str, Any] = {"id": c, "type": it_type, "text_key": c}
            if lik is None and obs_range is not None:
                it["min"] = obs_range["min"]
                it["max"] = obs_range["max"]
            items.append(it)
        definition["items"] = items

        reference_items: dict[str, Any] | None = None
        if ref_match is not None:
            ref_ids: dict[str, Any] = {}
            for cn, rid in zip(
                ref_match["column_name"].tolist(), ref_match["ref_item_id"].tolist(), strict=True
            ):
                ref_ids.setdefault(str(cn), rid)
            matched_refs = {c: ref_ids[c] for c in cols if c in ref_ids and not _na(ref_ids[c])}
            if matched_refs:
                reference_items = matched_refs

        coding: dict[str, int] | None = None
        if ref_match is not None:
            coding = {}
            for cn, rev in zip(
                ref_match["column_name"].tolist(), ref_match["ref_reverse"].tolist(), strict=True
            ):
                if not _na(rev):
                    coding[str(cn)] = -1 if bool(rev) else 1
        if coding:
            dim_id = _osd_safe_code(scale if named else g_prefix[i])
            dim_id = _pstr(dim_id).replace("-", "_").lower()
            n_rev = sum(1 for v in coding.values() if v == -1)
            definition["dimensions"] = [
                {
                    "id": dim_id,
                    "name": scale if named else g_prefix[i],
                    "description": (
                        f"Total score over the {len(coding):d} item{plural(len(coding))} matched "
                        f"to the reference instrument. {n_rev:d} reverse-keyed."
                    ),
                }
            ]
            definition["scoring"] = {
                dim_id: {
                    "method": "sum_coded",
                    "items": coding,
                    "description": "Reverse-coding taken from the reference instrument's "
                    "published scoring, not inferred from the data.",
                }
            }
        else:
            definition["dimensions"] = []
            definition["scoring"] = {}

        orphan_total = totals_only and not redundant_total
        ref_block = _osd_reference_block(reference, ref_match)
        mc: dict[str, Any] = {
            "scale_source": cp["source"],
            "provenance": cp["provenance"],
        }
        if not _na(g_conf[i]):
            mc["confidence"] = g_conf[i]
        if orphan_total:
            mc["kind"] = "scale_total_only"
        if _scale_items_scored_correct(cols, _pstr(file), columns_df, labels_df):
            mc["item_scoring"] = "correct_incorrect"
        if orphan_total:
            mc["note"] = _TOTAL_NOTE
        if ref_block is not None:
            mc["reference"] = ref_block
        mc["source_files"] = [file]
        mc["n_columns"] = g_ncol[i]
        if g_max[i] is not None and not _na(g_max[i]):
            mc["declared_length"] = g_max[i]
        if g_ev is not None and isinstance(g_ev[i], list) and len(g_ev[i]) > 0:
            mc["evidence"] = g_ev[i]
        if g_rule_p is not None and not _na(g_rule_p[i]):
            mc["rule_p"] = g_rule_p[i]
        if g_rule_sources is not None and _ok(g_rule_sources[i]):
            mc["rule_sources"] = g_rule_sources[i]
        if lopts["source"] is not None:
            mc["response_source"] = lopts["source"]
        if reference_items is not None:
            mc["reference_items"] = reference_items
        undoc = [c for c in cols if not documented[c]]
        if undoc:
            mc["item_text_from_column_name"] = undoc

        text: dict[str, str] = {c: c for c in cols}
        text.update(translations_en)
        text.update(lopts_text)
        osd = OsdDefinition(
            osd_version="1.1.0",
            definition=definition,
            translations={"default": text},
        )
        osd["_metacheck"] = mc
        osd.attrs["code"] = code
        osd.attrs["orphan_total"] = orphan_total
        osd.attrs["scale"] = scale if named else None
        osd.attrs["dedup_key"] = (
            _pstr(None if _na(code) else str(code).lower())
            + "\x02"
            + "\x01".join(sorted((_pstr(c) for c in cols), key=r_sort_key))
        )
        out.append(osd)
    return _osd_dedup_by_source(out)


def _osd_reference_block(reference: Any, ref_match: pd.DataFrame | None) -> dict[str, Any] | None:
    """The ``_metacheck$reference`` block of a known instrument."""
    if reference is None:
        return None
    n_matched = 0 if ref_match is None else int(ref_match["ref_item_id"].notna().sum())
    meta = reference["meta"]
    m = meta.iloc[0] if isinstance(meta, pd.DataFrame) else meta

    def g(k: str) -> Any:
        v = m.get(k)
        return None if _na(v) else v

    alphas: list[float] = []
    scoring = reference.get("scoring")
    if isinstance(scoring, pd.DataFrame) and "alpha" in scoring.columns:
        alphas = [float(a) for a in scoring["alpha"].tolist() if not _na(a)]
    n_items = g("n_items")
    block: dict[str, Any] = {"registry": "OpenScales", "code": g("code"), "name": g("name")}
    for k in ("license", "citation", "url"):
        v = g(k)
        if v is None or v != "":  # nzchar(NA) is TRUE: an NA field is kept (as NA)
            block[k] = v
    block["n_items"] = n_items
    block["n_reverse"] = g("n_reverse")
    block["items_matched"] = n_matched
    if alphas:
        block["alpha_range"] = {"min": min(alphas), "max": max(alphas)}
    if n_matched > 0 and n_items is not None and n_matched < n_items:
        block["note"] = (
            f"Matched {n_matched:d} of the reference instrument's {int(n_items):d} items by "
            "wording. The remaining items may not be shared, or may be worded differently "
            "in this codebook."
        )
    elif n_matched == 0:
        block["note"] = (
            "The scale NAME matches a known instrument, but no item wording could be matched "
            "to it — the codebook may not record item text, or this may be a different "
            "version of the instrument."
        )
    return block


def _osd_dedup_by_source(osds: list[OsdDefinition]) -> list[OsdDefinition]:
    """Merge OSD objects of the same scale seen in several files.

    Port of ``.osd_dedup_by_source()``: the first object is kept and records
    every file under ``_metacheck$source_files``.
    """
    if not osds:
        return osds
    kept: list[OsdDefinition] = []
    seen: dict[str, int] = {}
    for o in osds:
        k = o.attrs.get("dedup_key") or ""
        if k != "" and k in seen:
            j = seen[k]
            mc = kept[j]["_metacheck"]
            mc["source_files"] = _unique(
                [*mc.get("source_files", []), *o["_metacheck"].get("source_files", [])]
            )
            continue
        kept.append(o)
        if k != "":
            seen[k] = len(kept) - 1
    return kept


_OSD_ITEM_TYPES = frozenset(
    {"inst", "section", "likert", "vas", "grid", "multi", "multicheck", "short", "long"}
)
_OSD_SCORING_METHODS = frozenset(
    {"mean_coded", "sum_coded", "sd", "weighted_sum", "weighted_mean", "sum_correct", "max", "min"}
)


def _osd_problems(osd: Any) -> list[str]:
    """Validate an OSD 1.1.0 scale record against required OpenScales fields.

    Port of ``R/mod-codebook_check.R::.osd_problems()``. Returns a list of
    problem descriptions, empty when valid.
    """
    out: list[str] = []

    def str1(x: Any) -> TypeGuard[str]:
        return isinstance(x, str)

    def whole(x: Any) -> TypeGuard[int | float]:
        return (
            isinstance(x, int | float)
            and not isinstance(x, bool)
            and math.isfinite(float(x))
            and float(x).is_integer()
        )

    if not isinstance(osd, Mapping):
        return ["the record is not a list"]
    if not str1(osd.get("osd_version")):
        out.append("osd_version is not a string")
    other = [
        str(k)
        for k in osd
        if k not in ("osd_version", "definition", "translations") and not str(k).startswith("_")
    ]
    if other:
        out.append("top-level keys that do not start with _: " + ", ".join(other))
    d = osd.get("definition")
    if not isinstance(d, Mapping):
        return [*out, "definition is missing"]
    tr = osd.get("translations")
    if not isinstance(tr, Mapping) or len(tr) == 0:
        out.append("translations is missing or not keyed by language")
    si = d.get("scale_info")
    si_map = si if isinstance(si, Mapping) else {}
    if not str1(si_map.get("name")):
        out.append("scale_info$name is not a string")
    if not str1(si_map.get("code")) or si_map.get("code") == "":
        out.append("scale_info$code is missing")
    items = d.get("items")
    if not isinstance(items, list) or len(items) == 0:
        out.append("there are no items")
        items = []
    keys: list[str] = []
    ids: list[str] = []
    for it in items:
        it_map = it if isinstance(it, Mapping) else {}
        it_id = it_map.get("id")
        if str1(it_id):
            ids.append(it_id)
        else:
            out.append("an item without an id")
            ids.append("")
        it_type = it_map.get("type")
        if not str1(it_type) or it_type not in _OSD_ITEM_TYPES:
            out.append(f"item {it_id or ''}: type is missing or unknown")
        if it_type != "section":
            tk = it_map.get("text_key")
            if str1(tk):
                keys.append(tk)
            else:
                out.append(f"item {it_id or ''}: text_key is missing")
    if len(ids) != len(set(ids)):
        out.append("item ids are not unique")
    lo = d.get("likert_options")
    if lo is not None:
        lo_map = lo if isinstance(lo, Mapping) else {}
        pts, lo_min, lo_max = lo_map.get("points"), lo_map.get("min"), lo_map.get("max")
        if whole(pts) and whole(lo_min) and whole(lo_max):
            if float(lo_max) != float(lo_min) + float(pts) - 1:
                out.append("likert_options: max is not min + points - 1")
        else:
            out.append("likert_options: points, min and max must be whole numbers")
        lo_labels = lo_map.get("labels")
        expected_len = int(pts) if whole(pts) else -1
        if not isinstance(lo_labels, list) or len(lo_labels) != expected_len:
            out.append("likert_options: labels must have one entry per point")
        lo_labels_list = lo_labels if isinstance(lo_labels, list) else []
        if not all(x is None or str1(x) for x in lo_labels_list):
            out.append("likert_options: a label is neither a key nor null")
        keys.extend(x for x in lo_labels_list if str1(x))
    elif any(
        isinstance(it, Mapping) and it.get("type") == "likert" and it.get("likert_points") is None
        for it in items
    ):
        out.append("likert items without likert_options")
    if isinstance(tr, Mapping):
        uniq_keys = list(dict.fromkeys(keys))
        for lang, tr_lang in tr.items():
            present = set(tr_lang.keys()) if isinstance(tr_lang, Mapping) else set()
            miss = [k for k in uniq_keys if k not in present]
            if miss:
                out.append(f"translations${lang} lacks the keys " + ", ".join(miss))
    sc = d.get("scoring")
    if not isinstance(sc, Mapping):
        out.append("scoring is not an object")
    else:
        for k, blk in sc.items():
            method = blk.get("method") if isinstance(blk, Mapping) else None
            if not str1(method) or method not in _OSD_SCORING_METHODS:
                out.append(f"scoring${k}: method is missing or unknown")
    for dm in d.get("dimensions") or []:
        dm_map = dm if isinstance(dm, Mapping) else {}
        if not str1(dm_map.get("id")) or not str1(dm_map.get("name")):
            out.append("a dimension without id or name")
        elif not isinstance(sc, Mapping) or dm_map["id"] not in sc:
            out.append(f"dimension {dm_map['id']} has no scoring block")
    return out


def _osd_reliability_in(df: pd.DataFrame, ids: Sequence[str], f: str) -> dict[str, Any] | None:
    """Reliability of *ids* in data frame *df* of file *f* (``.osd_reliability_in()``)."""
    from metacheck.datacheck.scale_reliability import _scale_reliability, _scale_versions

    df_cols = set(_names(df))
    present = [c for c in ids if c in df_cols]
    if len(present) < 2:
        return None

    def r3(x: Any) -> Any:
        if x is None:
            return None
        if isinstance(x, Mapping):
            return {k: r3(v) for k, v in x.items()}
        fv = float(x)
        return math.nan if math.isnan(fv) else float(r_round(fv, 3))

    def sub_df(cols: Sequence[str]) -> pd.DataFrame:
        pos = {c: j for j, c in reversed(list(enumerate(_names(df))))}
        return df.iloc[:, [pos[c] for c in cols]]

    def one(cols: Sequence[str]) -> dict[str, Any]:
        rel = _scale_reliability(sub_df(cols))
        rec: dict[str, Any] = {
            "n_items": rel["n_items"],
            "n_complete": rel["n_complete"],
            "alpha": r3(rel["alpha"]),
            "alpha_standardized": r3(rel["alpha_standardized"]),
            "omega_total": r3(rel["omega_total"]),
            "mean_r": r3(rel["mean_r"]),
            "alpha_as_stored": r3(rel["alpha_as_stored"]),
        }
        if rel.get("reversed"):
            rec["reversed"] = list(rel["reversed"])
        if rel.get("item_rest_r"):
            rec["item_rest_r"] = r3(rel["item_rest_r"])
        if rel.get("dropped"):
            rec["dropped"] = list(rel["dropped"])
        if rel.get("note") is not None:
            rec["note"] = rel["note"]
        return rec

    rel = one(present)
    vers = _scale_versions(sub_df(present)) if rel["n_complete"] < 10 else None
    if vers:
        rel["note"] = (
            f"the items are in {len(vers):d} parallel versions, each answered by other "
            "respondents; reliability is given for each version"
        )
        rel["versions"] = [{"items": list(v), **one(v)} for v in vers]
    return {"file": f, **rel}


def _osd_add_reliability(
    osds: Sequence[Any], previews: Mapping[str, pd.DataFrame] | None
) -> list[Any]:
    """Attach per-file reliability to each OpenScales record (``.osd_add_reliability()``)."""
    if not osds or not previews:
        return list(osds)
    out: list[Any] = []
    for o in osds:
        defn = o.get("definition") if isinstance(o, Mapping) else None
        items = defn.get("items") if isinstance(defn, Mapping) else None
        ids = [str(it.get("id") or "") for it in (items or []) if isinstance(it, Mapping)]
        mc = o.get("_metacheck") if isinstance(o, Mapping) else None
        src_files = mc.get("source_files") if isinstance(mc, Mapping) else None
        files = _unique(
            f
            for f in (src_files or [])
            if isinstance(f, str) and f in previews and previews[f] is not None
        )
        if not files or len(ids) < 2:
            out.append(o)
            continue
        by_file: dict[str, dict[str, Any]] = {}
        for f in files:
            r = _osd_reliability_in(previews[f], ids, f)
            if r is not None:
                by_file[f] = r
        if not by_file:
            out.append(o)
            continue
        if isinstance(o, OsdDefinition):
            new_o: Any = OsdDefinition(o)
            new_o.attrs = dict(o.attrs)
        else:
            new_o = dict(o)
        new_mc = dict(mc or {})
        first_rel = next(iter(by_file.values()))
        new_mc["reliability"] = first_rel
        if len(by_file) > 1:
            new_mc["reliability_by_file"] = by_file
        new_o["_metacheck"] = new_mc
        out.append(new_o)
    return out


def _scale_groups_filter(
    scale_groups: pd.DataFrame | None,
    previews: Mapping[str, pd.DataFrame] | None,
    min_rows: int = 10,
    min_alpha: float = 0.3,
) -> pd.DataFrame | None:
    """Drop groups whose answers show they are not scales (``.scale_groups_filter()``).

    Never mutates *scale_groups*; attaches ``attrs["dropped"]`` listing removed
    groups with columns ``source_file``, ``prefix``, ``scale``, ``columns``,
    ``n_complete``, ``alpha``, ``reason``.
    """
    from metacheck.datacheck.scale_reliability import _scale_reliability, _scale_versions

    none = pd.DataFrame(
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
    if scale_groups is None:
        return None
    if len(scale_groups) == 0:
        out_empty = scale_groups.copy()
        out_empty.attrs = {**scale_groups.attrs, "dropped": none}
        return out_empty

    n = len(scale_groups)
    src = _vals(scale_groups, "scale_source") or [None] * n
    conf = _vals(scale_groups, "confidence") or [None] * n
    sfiles = _vals(scale_groups, "source_file") or [None] * n
    prefixes = _vals(scale_groups, "prefix") or [None] * n
    scales = _vals(scale_groups, "scale") or [None] * n
    cols_list = scale_groups["columns"].tolist()

    named_outside = [
        (s in ("manuscript", "task_matched")) or (s == "matched" and c == "high")
        for s, c in zip(src, conf, strict=True)
    ]
    reasons: list[str | None] = [None] * n
    n_comp: list[int | None] = [None] * n
    alphas: list[float] = [math.nan] * n
    previews_map = previews or {}

    for i in range(n):
        df = previews_map.get(sfiles[i])
        if df is None or not isinstance(df, pd.DataFrame):
            continue
        df_names = _names(df)
        df_pos = {c: j for j, c in reversed(list(enumerate(df_names)))}
        cols = [str(c) for c in (cols_list[i] or []) if str(c) in df_pos]
        if len(cols) < 2:
            continue
        sub_df = df.iloc[:, [df_pos[c] for c in cols]]
        rel = _scale_reliability(sub_df, min_rows=min_rows)
        n_comp[i] = int(rel["n_complete"])
        alphas[i] = float(rel["alpha"])
        if rel["n_complete"] < min_rows:
            if _scale_versions(sub_df, min_rows=min_rows) is None:
                reasons[i] = f"fewer than {min_rows:d} rows with a value for every item"
        elif math.isnan(alphas[i]):
            reasons[i] = "fewer than two items that vary"
        elif alphas[i] < min_alpha:
            reasons[i] = f"Cronbach's alpha {alphas[i]:.2f}, below {min_alpha:.2f}"

    drop = [r is not None and not no for r, no in zip(reasons, named_outside, strict=True)]
    keep_idx = [i for i, d in enumerate(drop) if not d]
    drop_idx = [i for i, d in enumerate(drop) if d]
    out = scale_groups.iloc[keep_idx].reset_index(drop=True).copy()
    out.attrs = dict(scale_groups.attrs)
    if drop_idx:
        dr = pd.DataFrame(
            {
                "source_file": pd.Series([sfiles[i] for i in drop_idx], dtype="string"),
                "prefix": pd.Series([prefixes[i] for i in drop_idx], dtype="string"),
                "scale": pd.Series([scales[i] for i in drop_idx], dtype="string"),
                "columns": pd.Series([list(cols_list[i]) for i in drop_idx], dtype=object),
                "n_complete": pd.Series(
                    [pd.NA if n_comp[i] is None else n_comp[i] for i in drop_idx], dtype="Int64"
                ),
                "alpha": pd.Series([alphas[i] for i in drop_idx], dtype="float64"),
                "reason": pd.Series([reasons[i] for i in drop_idx], dtype="string"),
            }
        )
    else:
        dr = none
    out.attrs["dropped"] = dr
    return out


# -----------------------------------------------------------------------------
# stage 3: self-generated construct labels
# -----------------------------------------------------------------------------

_SELFGEN_PROMPT = " ".join(
    [
        "You are given ONE block of survey/rating items from a dataset: their column",
        "names (which often contain meaningful words), any documented item wording,",
        "and (optionally) sentences from the paper that mention these variables. The",
        "block does NOT match a known published instrument. Give a short, natural",
        "CONSTRUCT LABEL for what the block measures (e.g. 'Positive trait ratings',",
        "'Environmental Concern'). Base it on the provided evidence — you MAY use",
        "meaningful words in the column names (including non-English words, e.g.",
        "Spanish 'buena'=good, 'mala'=bad) together with the wording and sentences.",
        "Only return an empty construct if the column names are opaque codes with no",
        "interpretable words AND there is no wording or paper text. Never invent a",
        "published scale name; describe the construct in plain words.",
    ]
)


def _identify_scales_selfgen(
    previews: Mapping[str, Any] | None,
    labels_df: pd.DataFrame,
    paper: Any,
    model: Any = None,
    params: Mapping[str, Any] | None = None,
    columns_df: pd.DataFrame | None = None,
    text_scales: pd.DataFrame | None = None,  # noqa: ARG001 - unused in R too
    max_calls: int = 40,
) -> pd.DataFrame:
    """LLM construct labels for scale-like blocks no instrument matched.

    Port of ``.identify_scales_selfgen()``: per candidate block (Likert blocks
    plus rating-like prefix groups) with some evidence (wording, paper
    context or interpretable name tokens), one call; ``scale_source`` is
    ``"self_generated"``. Synonymous labels within a file are merged.
    """
    from metacheck._r import bind_rows
    from metacheck.datacheck.checks import _detect_scale_blocks, _scale_block_is_ratinglike
    from metacheck.llm.types import type_object, type_string

    if not previews:
        return _empty_scale_frame(None)
    have = labels_df is not None and all(
        c in labels_df.columns for c in ("source_file", "column_name", "scale")
    )
    named_key: set[str] = set()
    if have:
        for f, c, sc in zip(
            _vals(labels_df, "source_file") or [],
            _vals(labels_df, "column_name") or [],
            _vals(labels_df, "scale") or [],
            strict=True,
        ):
            if _ok(sc):
                named_key.add(_key(f, c))
    wording = _Wording(labels_df)

    def wording_of(file: Any, cols: Sequence[Any]) -> list[Any]:
        idx = wording.rows(file, cols)
        if not idx:
            return []
        return [w for w in wording.parts(idx) if _ok(w)]

    pff = _PaperForFile(paper, labels_df)
    sg_index = _scale_group_index(labels_df)
    type_spec = type_object(
        construct=type_string(
            "Short construct label for what these items measure (e.g. 'Institutional Trust', 'Environmental Concern'), or empty if the text does not say."
        ),
        confidence=type_string("high, medium, or low."),
    )

    def candidate_blocks(df: pd.DataFrame, file: Any) -> list[list[str]]:
        names = _names(df)
        blocks = [[names[j] for j in ci] for ci in _detect_scale_blocks(df)]
        sga = _scale_group_args(df, file, labels_df, sg_index)
        groups = _scale_prefix_groups(
            df, scale_group=sga["scale_group"], qualtrics=sga["qualtrics"]
        ).values()
        blocks.extend(
            list(g["columns"])
            for g in groups
            if _scale_block_is_ratinglike(g["columns"], file, columns_df)
        )
        out: list[list[str]] = []
        for b in blocks:
            if b not in out:
                out.append(b)
        return out

    out: list[pd.DataFrame] = []
    model_used: str | None = None
    n_calls = 0
    for file, df in previews.items():
        if df is None or _ncol(df) < _SCALE_MIN_ITEMS:
            continue
        for nms in candidate_blocks(df, file):
            if any(_key(file, c) in named_key for c in nms):
                continue
            wd = wording_of(file, nms)
            ctx = (
                _scale_paper_context(pff(file), _scale_name_prefixes([nms[0]]), wd)
                if _has_text(pff(file))
                else []
            )
            tokens = _unique(t for n in nms for t in strsplit([(n or "").lower()], "[^a-z]+")[0])
            tokens = [t for t in tokens if len(t) >= 3]
            if not wd and not ctx and not tokens:
                continue
            tokens_only = not wd and not ctx
            if n_calls >= max_calls:
                break
            n_calls += 1
            text_in = (
                "Column names:\n"
                + "\n".join(f"- {n}" for n in nms)
                + "\n\nItem wording:\n"
                + ("\n".join(f"- {_pstr(w)}" for w in wd) if wd else "(none documented)")
                + (
                    "\n\nRelevant paper sentences:\n" + "\n".join(f"- {s}" for s in ctx)
                    if ctx
                    else ""
                )
            )
            resp = _llm_try(
                text=pd.DataFrame({"text": [text_in]}),
                text_col="text",
                system_prompt=_SELFGEN_PROMPT,
                type=type_spec,
                model=_resolve_model(model),
                params=dict(params or {}),
                phase="Labelling scales",
            )
            if (
                not isinstance(resp, pd.DataFrame)
                or len(resp) == 0
                or "construct" not in resp.columns
            ):
                continue
            if model_used is None:
                model_used = _resp_model(resp)
            construct = _first(resp["construct"].tolist())
            construct = "" if construct is None else construct
            construct = None if _na(construct) else trimws(as_character(construct))
            if construct is None or construct == "" or construct.lower() in _NOT_A_NAME:
                continue
            conf = _first(resp["confidence"].tolist()) if "confidence" in resp.columns else "medium"
            conf = None if _na(conf) else trimws(as_character(conf)).lower()
            if conf not in ("high", "medium", "low"):
                conf = "medium"
            if tokens_only:
                conf = "low"
            out.append(_scale_rows(file, nms, construct, conf, "self_generated"))
        if n_calls >= max_calls:
            break
    res = bind_rows(out) if out else _empty_scale_frame(None)
    res.attrs = {}
    res = cast(pd.DataFrame, _selfgen_merge_synonyms(res))
    res.attrs["llm_model"] = model_used
    return res


_SYNONYM_STOP = frozenset(
    [
        "scale",
        "score",
        "scores",
        "ratings",
        "rating",
        "assessment",
        "task",
        "level",
        "levels",
        "during",
        "the",
        "of",
        "a",
        "an",
        "and",
        "or",
        "for",
        "to",
        "in",
        "on",
        "data",
        "metrics",
        "measure",
    ]
)


def _synonym_tokens(s: Any) -> list[str]:
    """``toks()`` of ``.selfgen_merge_synonyms()``: lower-cased word tokens.

    (R strips ``[^a-z ]`` before lower-casing, so capital letters become
    spaces -- "Emotion Recognition" -> "motion ecognition" -- and capitalised
    labels never merge with lower-case ones.)
    """
    x = gsub("[^a-z ]+", " ", _pstr(s).lower()) or ""
    t = _unique(strsplit([x], "\\s+")[0])
    return [w for w in t if w is not None and len(w) > 0 and w not in _SYNONYM_STOP]


def _selfgen_merge_synonyms(res: pd.DataFrame | None) -> pd.DataFrame | None:
    """Collapse synonymous self-generated labels within a file (subset word sets).

    Port of ``.selfgen_merge_synonyms()``.
    """
    if res is None or len(res) == 0 or "scale" not in res.columns:
        return res
    files = _vals(res, "source_file") or []
    scales = _vals(res, "scale") or []
    new = list(scales)
    changed = False
    for f in _unique(files):
        idx = [i for i, ff in enumerate(files) if ff is not None and ff == f]
        if len(idx) < 2:
            continue
        names_f = _unique(scales[i] for i in idx)
        if len(names_f) < 2:
            continue
        tk = [_synonym_tokens(nm) for nm in names_f]
        order = sorted(range(len(tk)), key=lambda i: len(tk[i]))
        canon = {j: names_f[j] for j in range(len(names_f))}
        pos: dict[Any, int] = {}
        for j, nm in enumerate(names_f):
            pos.setdefault(nm, j)
        for a in order:
            for b in order:
                if a == b:
                    continue
                if tk[a] and all(t in tk[b] for t in tk[a]):
                    canon[pos[names_f[b]]] = canon[pos[names_f[a]]]
        for i in idx:
            v = canon[pos[scales[i]]]
            if v != new[i]:
                new[i] = v
                changed = True
    if not changed:
        return res
    out = res.copy()
    out["scale"] = pd.Series(new, index=out.index, dtype="string")
    return out


def _drop_derived_columns(
    previews: Mapping[str, pd.DataFrame] | None, columns_df: pd.DataFrame | None
) -> dict[str, pd.DataFrame]:
    """Tables without columns data_check found to be derived (``copy_of`` / ``score_of``).

    Port of ``R/mod-codebook_check.R::.drop_derived_columns()``. Never mutates
    *previews* or its DataFrames.
    """
    if not previews:
        return {}
    out = dict(previews)
    if not isinstance(columns_df, pd.DataFrame) or len(columns_df) == 0:
        return out
    n = len(columns_df)
    derived = [False] * n
    for f in ("copy_of", "score_of"):
        if f in columns_df.columns:
            vals = _vals(columns_df, f) or [None] * n
            derived = [d or _ok(v) for d, v in zip(derived, vals, strict=True)]
    if not any(derived):
        return out
    sfiles = _vals(columns_df, "source_file") or [None] * n
    cnames = _vals(columns_df, "column_name") or [None] * n
    drop_by_file: dict[str, set[str]] = {}
    for is_d, sf, cn in zip(derived, sfiles, cnames, strict=True):
        if is_d and sf is not None and cn is not None:
            drop_by_file.setdefault(str(sf), set()).add(str(cn))
    for f, drop_cols in drop_by_file.items():
        if f not in out:
            continue
        df = out[f]
        if not isinstance(df, pd.DataFrame):
            continue
        keep = [j for j, c in enumerate(df.columns) if str(c) not in drop_cols]
        out[f] = df.iloc[:, keep]
    return out


def _scale_numbers_from_answers(
    previews: Mapping[str, pd.DataFrame] | None, columns_df: pd.DataFrame | None
) -> dict[str, Any]:
    """Replace numbered text rating answers with their numbers for scale stages.

    Port of ``R/mod-codebook_check.R::.scale_numbers_from_answers()``. Never
    mutates *previews* or *columns_df*; returns ``{"previews", "columns"}``.
    """
    import numpy as np

    from metacheck.datacheck._relations import _answer_numbers

    out_previews = dict(previews) if previews else {}
    if (
        not out_previews
        or not isinstance(columns_df, pd.DataFrame)
        or len(columns_df) == 0
        or not all(c in columns_df.columns for c in ("answer_order", "source_file", "column_name"))
    ):
        return {"previews": out_previews, "columns": columns_df}

    ao = _vals(columns_df, "answer_order") or []
    rows = [i for i, v in enumerate(ao) if v == "numbers in the answers"]
    if not rows:
        return {"previews": out_previews, "columns": columns_df}

    cols_out = columns_df.copy()
    sfiles = _vals(cols_out, "source_file") or []
    cnames = _vals(cols_out, "column_name") or []

    def set_cell(r: int, field_name: str, val: Any) -> None:
        if field_name not in cols_out.columns:
            return
        col = cols_out[field_name]
        if pd.api.types.is_string_dtype(col.dtype) or col.dtype == object:
            v_set: Any = pd.NA if _na(val) else str(as_character(val))
        elif pd.api.types.is_bool_dtype(col.dtype):
            v_set = pd.NA if _na(val) else bool(val)
        elif pd.api.types.is_integer_dtype(col.dtype):
            v_set = pd.NA if _na(val) else int(val)
        else:
            v_set = math.nan if _na(val) else float(val)
        cols_out.iat[r, cast(int, cols_out.columns.get_loc(field_name))] = v_set

    copied_dfs: set[str] = set()
    for r in rows:
        f = sfiles[r]
        cn = cnames[r]
        if f is None or cn is None or f not in out_previews:
            continue
        df = out_previews[f]
        if not isinstance(df, pd.DataFrame) or cn not in set(_names(df)):
            continue
        col_s = _column(df, str(cn))
        is_text_or_cat = (
            isinstance(col_s.dtype, pd.CategoricalDtype)
            or pd.api.types.is_string_dtype(col_s.dtype)
            or col_s.dtype == object
        )
        if not is_text_or_cat or pd.api.types.is_bool_dtype(col_s.dtype):
            continue
        raw_vals = [None if _na(v) else (str(v).strip(" \t\r\n") or None) for v in col_s.tolist()]
        u = _unique(v for v in raw_vals if v is not None)
        num = _answer_numbers(u) if u else None
        if num is None:
            continue
        u_map = {
            k: (math.nan if not math.isfinite(v) else float(v)) for k, v in zip(u, num, strict=True)
        }
        y = [math.nan if v is None else u_map[v] for v in raw_vals]
        valid = [v for v in y if not math.isnan(v)]
        if not valid:
            continue
        if f not in copied_dfs:
            df = df.copy()
            out_previews[f] = df
            copied_dfs.add(f)
        # Assign to first matching column position
        col_pos = _names(df).index(str(cn))
        df_new_series = pd.Series(y, index=df.index, dtype="float64")
        if list(df.columns).count(df.columns[col_pos]) == 1:
            df[df.columns[col_pos]] = df_new_series
        else:
            df.iloc[:, col_pos] = df_new_series
        set_cell(r, "min", min(valid))
        set_cell(r, "max", max(valid))
        set_cell(r, "mean", float(np.mean(valid)))
        set_cell(r, "sd", float(np.std(valid, ddof=1)) if len(valid) > 1 else math.nan)
        set_cell(r, "n_unique", len(set(valid)))
        set_cell(r, "whole", all(v == math.floor(v) for v in valid))
        set_cell(r, "representation", "numeric")
    return {"previews": out_previews, "columns": cols_out}


_IDENTIFY_SCALES_PROMPT = " ".join(
    [
        "You are given the survey-item columns of one data file, each as",
        "'<number>. <variable_name>: <item wording>' (wording omitted when unknown).",
        "Split these columns into the distinct psychometric scales they form, and",
        "name each scale. For every scale you recognise, return its common published",
        "name (e.g. PANAS, Rosenberg Self-Esteem Scale, Big Five Inventory, SVO",
        "Slider), a confidence, and the exact list of its member column names.",
        "Base identification on: the item wording; a well-known variable-name prefix",
        "(RSE, PANAS, BFI, PSS, DOS); and \u2014 most reliably \u2014 any instruments named in",
        "the paper's text or sentences provided below. When the paper names an",
        "instrument and the items plausibly match it, confirm that instrument.",
        "",
        "Only report a scale you are REASONABLY CERTAIN of: use confidence 'high'",
        "when the paper names the instrument or the items are an unmistakable match,",
        "'medium' when the name/wording strongly implies a specific published",
        "instrument, and DO NOT report the scale at all (omit it) when you would only",
        "be guessing. Never invent a scale for generic names like Q1, V3, item5, and",
        "never report 'low' confidence \u2014 omit those instead.",
    ]
)


def codebook_identify_scales(
    previews: Mapping[str, Any] | None,
    labels_df: pd.DataFrame | None,
    model: Any = None,
    params: Mapping[str, Any] | None = None,
    paper: Any = None,
    max_calls: int = 40,
    text_scales: pd.DataFrame | None = None,
) -> pd.DataFrame:
    """Identify psychometric scales from Likert blocks using an LLM.

    Port of ``R/mod-codebook_check.R::codebook_identify_scales()``.
    """
    from metacheck._r import bind_rows
    from metacheck.datacheck.checks import _detect_scale_blocks
    from metacheck.llm.types import type_array, type_object, type_string
    from metacheck.report.blocks import cap_gate_count

    lbl_index: dict[str, int] = {}
    l_label = _vals(labels_df, "label") or []
    if labels_df is not None and all(
        c in labels_df.columns for c in ("source_file", "column_name")
    ):
        for i, (f, c) in enumerate(
            zip(
                _vals(labels_df, "source_file") or [],
                _vals(labels_df, "column_name") or [],
                strict=True,
            )
        ):
            lbl_index.setdefault(_key(f, c), i)

    def label_of(file: Any, col: Any) -> Any:
        i = lbl_index.get(_key(file, col))
        return l_label[i] if i is not None and i < len(l_label) else None

    pff = _PaperForFile(paper, labels_df)
    llm_named = (
        [s for s in (_vals(text_scales, "scale_name") or []) if _ok(s)]
        if isinstance(text_scales, pd.DataFrame) and len(text_scales) > 0
        else []
    )

    def paper_scales_for(file: Any) -> list[str]:
        p = pff(file)
        if not _has_text(p):
            return []
        return _unique([*llm_named, *_scan_paper_for_scales(p)])

    file_items: dict[str, dict[str, Any]] = {}
    for file, df in (previews or {}).items():
        if df is None or _ncol(df) < _SCALE_MIN_ITEMS:
            continue
        blocks = _detect_scale_blocks(df)
        cols = [j for b in blocks for j in b]
        if not cols:
            continue
        all_nms = _names(df)
        nms = [all_nms[j] for j in cols]
        labs = [label_of(file, cn) for cn in nms]
        file_items[file] = {"nms": nms, "labs": labs, "sig": "\x1f".join(nms)}

    n_detected = len(file_items)
    if n_detected == 0:
        res = _empty_scale_frame(None)
        res.attrs.update({"llm_model": None, "n_detected": 0, "n_skipped": 0})
        return res

    sigs = {f: it["sig"] for f, it in file_items.items()}
    uniq_sigs = _unique(sigs.values())

    def has_basis(sig: str) -> bool:
        rep = next(f for f, s in sigs.items() if s == sig)
        it = file_items[rep]
        prefixes = _scale_name_prefixes(it["nms"])
        has_wording = sum(_ok(x) for x in it["labs"]) >= 2
        all_generic = all(
            (not _ok(p)) or bool(grepl("^(v|q|x|col|var|item|value)$", _pstr(p))) for p in prefixes
        )
        return has_wording or not all_generic

    callable_sigs = [s for s in uniq_sigs if has_basis(s)]
    n_skipped = len(uniq_sigs) - len(callable_sigs)
    if len(callable_sigs) > max_calls:
        res = _empty_scale_frame(None)
        res.attrs.update(
            {
                "llm_model": None,
                "n_detected": n_detected,
                "n_skipped": n_skipped,
                "gated": cap_gate_count(
                    len(callable_sigs),
                    "codebook_max_calls",
                    max_calls,
                    "survey layout",
                    context="scale identification",
                    action="identify",
                ),
                "n_needed": len(callable_sigs),
            }
        )
        return res

    type_spec = type_object(
        scales=type_array(
            type_object(
                scale=type_string(
                    "Common published name of the instrument these items form (e.g. 'PANAS', 'Rosenberg Self-Esteem Scale')."
                ),
                confidence=type_string("high, medium, or low."),
                columns=type_array(
                    type_string("An exact item column name belonging to this scale.")
                ),
            )
        )
    )

    out: list[pd.DataFrame] = []
    model_used: str | None = None
    for sig in callable_sigs:
        files_here = [f for f, s in sigs.items() if s == sig]
        rep_file = files_here[0]
        it = file_items[rep_file]
        nms, labs = it["nms"], it["labs"]
        prefixes = _scale_name_prefixes(nms)
        items_txt = [f"{n}: {lb}" if _ok(lb) else n for n, lb in zip(nms, labs, strict=True)]
        listing = "\n".join(f"{k}. {t}" for k, t in enumerate(items_txt, 1))
        ctx = (
            _scale_paper_context(pff(rep_file), prefixes, labs) if _has_text(pff(rep_file)) else []
        )
        paper_scales = paper_scales_for(rep_file)
        text_in = listing
        if paper_scales:
            text_in += (
                "\n\nInstruments named in the paper's text (candidates to confirm if the"
                " items match one of them): " + ", ".join(paper_scales)
            )
        if ctx:
            text_in += (
                "\n\nRelevant sentences from the paper (may name the instrument):\n"
                + "\n".join(f"- {s}" for s in ctx)
            )
        resp = _strip(
            _llm_try(
                text=pd.DataFrame({"text": [text_in]}),
                text_col="text",
                system_prompt=_IDENTIFY_SCALES_PROMPT,
                type=type_spec,
                model=_resolve_model(model),
                params=dict(params or {}),
                phase="Identifying scales",
            ),
            "scales",
        )
        if not isinstance(resp, pd.DataFrame) or len(resp) == 0 or "scale" not in resp.columns:
            continue
        if model_used is None:
            model_used = _resp_model(resp)
        nms_set = set(nms)
        for k in range(len(resp)):
            sc_raw = resp["scale"].iat[k]
            cf_raw = resp["confidence"].iat[k] if "confidence" in resp.columns else ""
            sc_s = "" if _na(sc_raw) else str(trimws(as_character(sc_raw)))
            cf_s = "" if _na(cf_raw) else str(trimws(as_character(cf_raw))).lower()
            if not sc_s or sc_s.lower() in ("unknown", "unclear", "na") or cf_s == "low":
                continue
            cols_raw: Any = resp["columns"].iat[k] if "columns" in resp.columns else []
            cols_k = [
                str(c)
                for c in (cols_raw if isinstance(cols_raw, list | tuple) else [cols_raw])
                if not _na(c) and str(c) in nms_set
            ]
            if len(cols_k) < _SCALE_MIN_ITEMS:
                continue
            final_conf = cf_s if cf_s else "medium"
            if (ctx and _scale_name_in_text(sc_s, ctx)) or (
                paper_scales and _scale_name_in_text(sc_s, paper_scales)
            ):
                final_conf = "high"
            out.extend(
                pd.DataFrame(
                    {
                        "source_file": pd.Series([f] * len(cols_k), dtype="string"),
                        "column_name": pd.Series(cols_k, dtype="string"),
                        "scale": pd.Series([sc_s] * len(cols_k), dtype="string"),
                        "confidence": pd.Series([final_conf] * len(cols_k), dtype="string"),
                    }
                )
                for f in files_here
            )
    res = bind_rows(out) if out else _empty_scale_frame(None)
    res.attrs = {"llm_model": model_used, "n_detected": n_detected, "n_skipped": n_skipped}
    return res


# -----------------------------------------------------------------------------
# LLM tiers 2 + 3: label merging and fuzzy column matching
# -----------------------------------------------------------------------------

_MERGE_PROMPT = " ".join(
    [
        "You are reviewing whether multiple label definitions for the same variable in a",
        "psychology dataset describe the same construct. If they do, return equivalent=true and",
        "the most human-readable single label as canonical; otherwise equivalent=false.",
    ]
)

_MATCH_PROMPT = " ".join(
    [
        "You are matching data column names to codebook variable names for a psychology dataset.",
        "Return only confident pairings referring to the same construct (abbreviations, naming",
        "conventions, underscores vs spaces). Do not guess; both names must appear verbatim in",
        "the lists provided.",
    ]
)


def codebook_match_llm(
    labels_df: pd.DataFrame,
    columns_df: pd.DataFrame | None,  # noqa: ARG001 - unused in R too
    codebook_vars_df: pd.DataFrame,
    model: Any = None,
    params: Mapping[str, Any] | None = None,
    max_calls: int = 40,
) -> dict[str, Any]:
    """Merge conflicting label definitions and fuzzy-match unlabelled columns with an LLM.

    Port of ``codebook_match_llm()``: conflicting definitions of a (paper,
    column) are merged into one canonical label when the model says they are
    equivalent; then, per paper, still-unlabelled columns are paired with
    still-unmatched codebook variables (batches of 50 x 50). Each tier is gated
    by *max_calls*. Returns ``{"labels_df", "n_matched", "n_merged", "model",
    "gates"}``.
    """
    from metacheck.datacheck.columns import normalize_varname
    from metacheck.llm.types import type_array, type_boolean, type_object, type_string
    from metacheck.report.blocks import cap_gate_count

    n_matched = 0
    n_merged = 0
    model_used: str | None = None
    gates: list[str] = []
    df = labels_df.copy()
    n = len(df)
    col_names = _vals(df, "column_name") or [None] * n
    norm_col = list(normalize_varname(col_names)) if n else []
    pids = _vals(df, "paper_id") or [None] * n
    label = _vals(df, "label") or [None] * n
    status = _vals(df, "label_status") or [None] * n
    method = _vals(df, "label_method") or [None] * n
    cbvar = _vals(df, "codebook_variable") or [None] * n
    lsource = _vals(df, "label_source") or [None] * n

    from metacheck.archives._parallel import map_ordered
    from metacheck.llm.core import _llm_workers

    resolved_model = _resolve_model(model)
    prm = dict(params or {})
    w = _llm_workers(resolved_model)

    conflict_idx = [i for i, s in enumerate(status) if s == "conflicting_definition"]
    if conflict_idx:
        keys = [_key(pids[i], col_names[i]) for i in conflict_idx]
        conflict_cols = _unique(keys)
        gate = cap_gate_count(
            len(conflict_cols),
            "codebook_max_calls",
            max_calls,
            "column with conflicting labels",
            context="label merging",
            action="merge",
        )
        if gate is not None:
            gates.append(gate)
            conflict_cols = []
        type_spec = type_object(
            equivalent=type_boolean("Whether all labels describe the same construct"),
            canonical=type_string("Best single label if equivalent, else empty", required=False),
        )
        conflict_items: list[tuple[list[int], str]] = []
        for key in conflict_cols:
            match_pos = [i for i, k in zip(conflict_idx, keys, strict=True) if k == key]
            idx1 = match_pos[0]
            labs = ["NA"] if label[idx1] is None else _r_strsplit_fixed(_pstr(label[idx1]), " | ")
            txt = f"Column: {_pstr(col_names[idx1])}\nCandidate labels:\n" + "\n".join(
                f"- {x}" for x in labs
            )
            conflict_items.append((match_pos, txt))

        def _ask_merge(txt: str) -> Any:
            return _llm_try(
                text=pd.DataFrame({"text": [txt]}),
                text_col="text",
                system_prompt=_MERGE_PROMPT,
                type=type_spec,
                model=resolved_model,
                params=dict(prm),
                phase="Matching codebook columns",
            )

        merge_resps = (
            map_ordered(
                _ask_merge,
                [txt for _, txt in conflict_items],
                workers=min(w, len(conflict_items)),
            )
            if w > 1 and len(conflict_items) > 1
            else [_ask_merge(txt) for _, txt in conflict_items]
        )
        for (match_pos, _), resp in zip(conflict_items, merge_resps, strict=True):
            if not isinstance(resp, pd.DataFrame) or len(resp) == 0:
                continue
            if model_used is None:
                model_used = _resp_model(resp)
            eq = _first(resp["equivalent"].tolist()) if "equivalent" in resp.columns else None
            if not is_true(eq):
                continue
            canonical = _first(resp["canonical"].tolist()) if "canonical" in resp.columns else ""
            if canonical is None and "canonical" not in resp.columns:
                canonical = ""
            if _na(canonical) or as_character(canonical) == "":
                continue
            for i in match_pos:
                label[i] = as_character(canonical)
                status[i] = "labelled"
                method[i] = "merged_llm"
            n_merged += len(match_pos)

    cb_pids = _vals(codebook_vars_df, "paper_id") or [None] * len(codebook_vars_df)
    cb_vars = _vals(codebook_vars_df, "codebook_variable") or [None] * len(codebook_vars_df)
    cb_labels = _vals(codebook_vars_df, "label") or [None] * len(codebook_vars_df)
    cb_src = _vals(codebook_vars_df, "codebook_source") or [None] * len(codebook_vars_df)
    cb_norm = list(normalize_varname(cb_vars)) if cb_vars else []
    match_type = type_object(
        matches=type_array(
            type_object(
                column_name=type_string("Exact column name from the data list"),
                codebook_variable=type_string("Exact variable name from the codebook list"),
            )
        )
    )

    fuzzy_sets: list[dict[str, Any]] = []
    for pid in _unique(pids):
        labels_paper_idx = [i for i, p in enumerate(pids) if p == pid]
        cbk_paper_idx = [i for i, p in enumerate(cb_pids) if p == pid]
        documented = [s in ("labelled", "llm") for s in status]
        unlabelled_idx = [i for i in labels_paper_idx if status[i] == "unlabelled"]
        matched_norm = set(
            _unique(
                _nv(cbvar[i])
                for i in range(n)
                if documented[i] and pids[i] == pid and cbvar[i] is not None
            )
        )
        unmatched = [i for i in cbk_paper_idx if cb_norm[i] not in matched_norm]
        unmatched = [
            i
            for i in unmatched
            if cb_labels[i] is not None and str(cb_labels[i]).strip(" \t\r\n") != ""
        ]
        n_cols = len(_unique(col_names[i] for i in unlabelled_idx))
        fuzzy_sets.append(
            {
                "unlabelled_idx": unlabelled_idx,
                "unmatched": unmatched,
                "n_requests": math.ceil(n_cols / 50) * math.ceil(len(unmatched) / 50),
            }
        )

    n_requests = sum(s["n_requests"] for s in fuzzy_sets)
    gate = cap_gate_count(
        n_requests,
        "codebook_max_calls",
        max_calls,
        "request",
        context="matching unlabelled columns to codebook variables",
        action="send",
    )
    if gate is not None:
        gates.append(gate)
        fuzzy_sets = []

    for fs in fuzzy_sets:
        unlabelled_idx = fs["unlabelled_idx"]
        unmatched = fs["unmatched"]
        if not unlabelled_idx or not unmatched:
            continue
        unlab_cols = _unique(col_names[i] for i in unlabelled_idx)
        norm_unmatched = [cb_norm[i] for i in unmatched]
        un_vars = [cb_vars[i] for i in unmatched]
        col_batches = [unlab_cols[i : i + 50] for i in range(0, len(unlab_cols), 50)]
        var_batches = [un_vars[i : i + 50] for i in range(0, len(un_vars), 50)]
        norm_unlab = [norm_col[i] for i in unlabelled_idx]
        pair_texts = [
            "Data columns (unlabelled):\n"
            + "\n".join(f"{k}. {_pstr(c)}" for k, c in enumerate(cols_b, 1))
            + "\n\nCodebook variables (unmatched):\n"
            + "\n".join(f"{k}. {_pstr(v)}" for k, v in enumerate(vars_b, 1))
            for cols_b in col_batches
            for vars_b in var_batches
        ]

        def _ask_match(txt: str) -> Any:
            return _strip(
                _llm_try(
                    text=pd.DataFrame({"text": [txt]}),
                    text_col="text",
                    system_prompt=_MATCH_PROMPT,
                    type=match_type,
                    model=resolved_model,
                    params=dict(prm),
                    phase="Matching codebook columns",
                ),
                "matches",
            )

        match_resps = (
            map_ordered(_ask_match, pair_texts, workers=min(w, len(pair_texts)))
            if w > 1 and len(pair_texts) > 1
            else [_ask_match(txt) for txt in pair_texts]
        )
        for resp in match_resps:
            if (
                not isinstance(resp, pd.DataFrame)
                or len(resp) == 0
                or not all(c in resp.columns for c in ("column_name", "codebook_variable"))
            ):
                continue
            if model_used is None:
                model_used = _resp_model(resp)
            for rc, rv in zip(
                resp["column_name"].tolist(), resp["codebook_variable"].tolist(), strict=True
            ):
                pnc = _nv(None if _na(rc) else rc)
                pnv = _nv(None if _na(rv) else rv)
                if pnc not in norm_unlab or pnv not in norm_unmatched:
                    continue
                var_row = norm_unmatched.index(pnv)
                # only the columns still without a label: a column matched in an
                # earlier batch was matched again, and counted twice
                rows = [
                    i for i in unlabelled_idx if norm_col[i] == pnc and status[i] == "unlabelled"
                ]
                if not rows:
                    continue
                j = unmatched[var_row]
                for i in rows:
                    label[i] = cb_labels[j]
                    cbvar[i] = cb_vars[j]
                    lsource[i] = cb_src[j]
                    status[i] = "llm"
                    method[i] = "llm"
                n_matched += len(rows)

    for col, values in (
        ("label", label),
        ("label_status", status),
        ("label_method", method),
        ("codebook_variable", cbvar),
        ("label_source", lsource),
    ):
        if n and (col in df.columns or any(v is not None for v in values)):
            df[col] = pd.Series(values, index=df.index, dtype="string")
    return {
        "labels_df": df,
        "n_matched": n_matched,
        "n_merged": n_merged,
        "model": model_used,
        "gates": gates,
    }


def _nv(x: Any) -> Any:
    """``normalize_varname()`` of one value."""
    from metacheck.datacheck.columns import normalize_varname

    return normalize_varname([x])[0]


def _r_strsplit_fixed(x: str, split: str) -> list[str]:
    """``strsplit(x, split, fixed = TRUE)[[1]]`` (no trailing empty string)."""
    return cast(list[str], strsplit([x], split, fixed=True)[0])
