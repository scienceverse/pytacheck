"""Naming and scoring classification of detected scales (port of ``R/scale-names.R``).

Used by ``codebook_check`` after candidate sets of columns are selected:

* :func:`_scale_names_from_text` names unnamed sets from abbreviations defined
  in the manuscript prose (:func:`_text_acronym_definitions`,
  :func:`_acronym_long_form`, :func:`_column_name_parts`).
* :func:`_scale_names_from_columns` names unnamed sets from English words at
  the start of their column names (:func:`_column_name_words`,
  :func:`_common_start`).
* :func:`_scale_names_llm` names remaining sets with an LLM, grounded in the
  manuscript sentences and item wording.
* :func:`_scale_items_scored_correct` identifies 0/1 knowledge-test or task
  items scored correct/incorrect rather than ratings.
"""

from __future__ import annotations

import contextlib
import functools
import gzip
import math
from collections.abc import Iterable, Mapping, Sequence
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING, Any

from metacheck._r.base import as_character, trimws
from metacheck._r.regex import compile_r, grepl, gsub, strsplit, sub
from metacheck._values import as_float, as_str, is_missing

if TYPE_CHECKING:
    import pandas as pd

__all__ = [
    "_acronym_bare_name",
    "_acronym_expand_name",
    "_acronym_long_form",
    "_acronym_pick_name",
    "_column_name_parts",
    "_column_name_words",
    "_common_start",
    "_is_en_us_word",
    "_scale_items_scored_correct",
    "_scale_names_from_columns",
    "_scale_names_from_text",
    "_scale_names_llm",
    "_text_acronym_definitions",
]

# Words of a name that need not give a letter of its abbreviation.
_ACRONYM_SKIP_WORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "at",
        "by",
        "for",
        "in",
        "of",
        "on",
        "or",
        "the",
        "to",
        "with",
        "revised",
        "short",
        "form",
        "version",
        "brief",
        "scale",
        "scales",
        "questionnaire",
        "inventory",
        "index",
        "test",
        "measure",
        "survey",
        "checklist",
        "schedule",
    }
)

# Version ending stripped from abbreviations (AAQ-II, DASS-21, PHQ9, NEO-PI-R, BFI-SF).
_ACRONYM_VERSION_RE = r"([- ]([0-9]+|[IVX]+|R|S|SF|LF)|[0-9]+)$"

_BARE_DROP_WORDS = (
    "revised",
    "short",
    "form",
    "version",
    "brief",
    "scale",
    "scales",
    "questionnaire",
    "inventory",
    "index",
    "test",
    "measure",
    "survey",
    "checklist",
    "schedule",
)
_BARE_DROP_RE = r"(?i)\b(" + "|".join(_BARE_DROP_WORDS) + r"|[0-9]+|[ivx]+)\b|[^A-Za-z0-9 ]"

# Words of a column name that say nothing of what the items measure.
_COLUMN_NAME_GENERIC_WORDS = frozenset(
    {
        "item",
        "items",
        "q",
        "question",
        "questions",
        "quest",
        "var",
        "variable",
        "response",
        "responses",
        "resp",
        "answer",
        "answers",
        "ans",
        "rating",
        "ratings",
        "rate",
        "score",
        "scores",
        "scale",
        "scales",
        "trial",
        "trials",
        "block",
        "part",
        "page",
        "sec",
        "section",
        "time",
        "wave",
        "pre",
        "post",
        "col",
        "column",
        "value",
        "values",
        "choice",
        "choices",
        "data",
        "survey",
        "test",
        "task",
    }
)

_SCALE_NAMES_LLM_PROMPT = (
    "Each set is a group of columns of a shared data file that together form one "
    "questionnaire scale or test, as found by a program. You get each set's column "
    "names, the range of its answers and, when a codebook gives it, the wording of "
    "some items, and sentences from the paper that describe the study's measures. "
    "For EACH set give the instrument it is, by its full name as the paper gives "
    "it, matching the set to the paper's description by its abbreviation, its "
    "number of items, its answer range and its item wording. Never expand an "
    "abbreviation yourself: an abbreviation stands for a name only when the paper "
    "or the item wording says so. When the paper does not name the set, give a "
    "short name of what the items measure from the item wording, or else from the "
    "whole words in the column names, and say where it came from in named_in; "
    "when neither gives one, leave the name empty and set named_in to none. An "
    "author-year citation is not a name, and neither is a column name. Return one "
    "entry per set, with the short values asked for in named_in and confidence."
)

_SF_RE = r"[A-Za-z][A-Za-z0-9]*(?:[- ][A-Za-z0-9]+){0,2}"
_ACRONYM_AFTER_RE = rf"[(\[]\s*({_SF_RE})\s*[;,)\]]"
_ACRONYM_BEFORE_RE = r"\b([A-Z][A-Za-z0-9]*(?:-[A-Za-z0-9]+){0,2})\s*[(\[]([^()\[\];,]+)[;,)\]]"
_WORD_PIECE_RE = "[A-Za-z0-9\u00c0-\u024f']+"
_FIXED_SCALE_SOURCES = frozenset({"manuscript", "dictionary", "matched", "task_matched"})
_FALLBACK_DICT_PATHS = (
    Path("/usr/share/dict/american-english"),
    Path("/usr/share/dict/words"),
)


def _unique_preserve(items: Iterable[str]) -> list[str]:
    return list(dict.fromkeys(items))


def _common_start(x: Sequence[str]) -> str:
    """The longest start the names share, without a trailing separator or number.

    Port of ``R/scale-candidates.R::.common_start()``.
    """
    if not x:
        return ""
    s = str(x[0])
    for y in x[1:]:
        ys = str(y)
        n = min(len(s), len(ys))
        i = 0
        while i < n and s[i] == ys[i]:
            i += 1
        s = s[:i]
    return str(sub("[-_. 0-9]+$", "", s))


@functools.cache
def _en_us_words() -> frozenset[str] | None:
    """Load the lowercase US-English word list (bundled SCOWL or system dict)."""
    with contextlib.suppress(OSError, FileNotFoundError, ModuleNotFoundError, gzip.BadGzipFile):
        bundled = resources.files("metacheck.resources").joinpath("data/en_us_words.txt.gz")
        if bundled.is_file():
            raw = gzip.decompress(bundled.read_bytes()).decode("utf-8")
            return frozenset(line.strip().lower() for line in raw.splitlines() if line.strip())
    for path in _FALLBACK_DICT_PATHS:
        try:
            if path.is_file():
                raw = path.read_text(encoding="utf-8", errors="ignore")
                # Keep lowercase-only alphabetic entries so proper nouns / ALL-CAPS
                # abbreviations (e.g. "AC") are excluded, matching hunspell_check(tolower(w)).
                return frozenset(
                    w for line in raw.splitlines() if (w := line.strip()).islower() and w.isalpha()
                )
        except OSError:
            continue
    return None


def _is_en_us_word(word: str) -> bool:
    """Whether *word* (lowercased) is in the US-English dictionary.

    Matches R's ``hunspell::hunspell_check(tolower(w), dict = hunspell::dictionary("en_US"))``
    using the bundled ``en_us_words.txt.gz`` when present, falling back to
    ``/usr/share/dict/american-english`` or ``/usr/share/dict/words``.
    """
    words = _en_us_words()
    if words is None or not word:
        return False
    return word.lower() in words


def _text_acronym_definitions(text: Any) -> pd.DataFrame:
    """The abbreviations a text defines, with their base form and full name.

    Port of ``R/scale-names.R::.text_acronym_definitions()``. Returns a data
    frame with columns ``abbreviation``, ``base`` and ``name``.
    """
    import pandas as pd

    none = pd.DataFrame(
        {
            "abbreviation": pd.Series([], dtype="string"),
            "base": pd.Series([], dtype="string"),
            "name": pd.Series([], dtype="string"),
        }
    )
    if text is None:
        return none
    if isinstance(text, str):
        raw_texts: list[Any] = [text]
    else:
        raw_texts = list(text)
    texts = [gsub(r"\s+", " ", s) for x in raw_texts if (s := as_str(x)) is not None and s]
    if not texts:
        return none

    rows: list[tuple[str, str, str]] = []

    def add(sf: str, words: str, from_end: bool) -> None:
        base = sf
        while True:
            b = sub(_ACRONYM_VERSION_RE, "", base)
            if b == base or len(gsub("[^A-Za-z]", "", b)) < 2:
                break
            base = b
        base = gsub("[^A-Za-z0-9]", "", base)
        if len(gsub("[^A-Z]", "", base)) < 2 or len(base) > 10:
            return
        nm = _acronym_long_form(base, words, from_end=from_end)
        if nm is not None:
            rows.append((sf, base, nm))

    pat_after = compile_r(_ACRONYM_AFTER_RE, perl=True)
    clause_re = compile_r(r"^.*[.;:()\[\]]\s", perl=True)
    for t in texts:
        for m in pat_after.finditer(t):
            sf = m.group(1)
            before = clause_re.sub("", t[: m.start()], count=1)
            add(sf, before, True)

    pat_before = compile_r(_ACRONYM_BEFORE_RE, perl=True)
    for t in texts:
        for m in pat_before.finditer(t):
            add(m.group(1), m.group(2), False)

    if not rows:
        return none
    deduped = list(dict.fromkeys(rows))
    return pd.DataFrame(
        {
            "abbreviation": pd.Series([r[0] for r in deduped], dtype="string"),
            "base": pd.Series([r[1] for r in deduped], dtype="string"),
            "name": pd.Series([r[2] for r in deduped], dtype="string"),
        }
    )


def _acronym_long_form(base: str, words: str, from_end: bool = True) -> str | None:
    """The shortest run of words spelling *base* in order, or ``None``.

    Port of ``R/scale-names.R::.acronym_long_form()``.
    """
    if not base or not words:
        return None
    letters = list(base.lower())
    n_let = len(letters)
    matches = list(compile_r(_WORD_PIECE_RE).finditer(words))
    if not matches:
        return None
    n_pieces = len(matches)
    n_max = n_let + 5
    if from_end:
        idx = list(reversed(range(max(0, n_pieces - n_max), n_pieces)))
    else:
        idx = list(range(min(n_pieces, n_max)))
    w = [m.group(0).lower() for m in matches]
    num_roman_re = compile_r("^([0-9]+|[ivx]+)$")
    skippable = [(x in _ACRONYM_SKIP_WORDS) or (num_roman_re.search(x) is not None) for x in w]

    def fits(ws: list[int]) -> bool:
        n_ws = len(ws)

        def f(li: int, wi: int) -> bool:
            if wi >= n_ws:
                return li >= n_let
            wd = w[ws[wi]]
            if skippable[ws[wi]] and f(li, wi + 1):
                return True
            if li >= n_let or wd[0] != letters[li]:
                return False
            if f(li + 1, wi + 1):
                return True
            rest = wd[1:]
            at = 0
            lj = li + 1
            while lj < n_let:
                p = rest.find(letters[lj], at)
                if p < 0:
                    break
                at = p + 1
                if f(lj + 1, wi + 1):
                    return True
                lj += 1
            return False

        return f(0, 0)

    for k in range(1, len(idx) + 1):
        ws = sorted(idx[:k])
        first = ws[0]
        if skippable[first] or w[first][0] != letters[0]:
            continue
        if fits(ws):
            return str(trimws(words[matches[ws[0]].start() : matches[ws[-1]].end()]))
    return None


def _bare_one(s: str) -> str:
    return str(trimws(gsub(r"\s+", " ", gsub(_BARE_DROP_RE, " ", s.lower(), perl=True))))


def _acronym_bare_name(x: str | Sequence[str | None]) -> str | list[str | None]:
    """A scale's name in lowercase without version words, instrument-kind words, numbers or punctuation.

    Port of ``R/scale-names.R::.acronym_bare_name()``.
    """
    if isinstance(x, str):
        return _bare_one(x)
    return [None if is_missing(v) else _bare_one(str(v)) for v in x]


def _acronym_pick_name(names: Sequence[str | None]) -> str | None:
    """The single fullest name a paper gives an abbreviation, or ``None`` on conflict.

    Port of ``R/scale-names.R::.acronym_pick_name()``.
    """
    clean = [s for v in names if (s := as_str(v)) is not None and s]
    if not clean or len({_bare_one(s) for s in clean}) > 1:
        return None
    return max(clean, key=len)


def _acronym_expand_name(name: str | None, defs: pd.DataFrame | None) -> str | None:
    """Expand a leading abbreviation to the paper's full name if unambiguously defined.

    Port of ``R/scale-names.R::.acronym_expand_name()``.
    """
    if defs is None or len(defs) == 0 or is_missing(name) or not str(name):
        return name
    name_s = str(name)
    head = sub(":.*$", "", name_s)
    rest = name_s[len(head) :]

    def key(s: str) -> str:
        return str(gsub("[^a-z0-9]", "", s.lower()))

    k = key(head)
    if not k:
        return name_s
    abbrs = defs["abbreviation"].tolist()
    bases = defs["base"].tolist()
    names = defs["name"].tolist()
    matched = [
        as_str(nm)
        for ab, bs, nm in zip(abbrs, bases, names, strict=True)
        if (not is_missing(ab) and key(str(ab)) == k) or (not is_missing(bs) and key(str(bs)) == k)
    ]
    full = _acronym_pick_name(matched) if matched else None
    return name_s if full is None else f"{full}{rest}"


def _column_name_parts(col: str) -> dict[str, list[str]]:
    """Parts of a column name that can be an abbreviation (``start`` and ``later``).

    Port of ``R/scale-names.R::.column_name_parts()``.
    """
    a = sub("^([A-Za-z]*).*$", r"\1", col)
    b = sub("^([A-Z]+(?=[A-Z][a-z])|[A-Z]+(?![a-z])|[A-Za-z][a-z]*).*$", r"\1", a, perl=True)
    raw_parts = strsplit(gsub("([a-z])([A-Z])", r"\1_\2", col), "[^A-Za-z0-9]+")
    p = [s for x in raw_parts if x and (s := sub("[0-9]+$", "", x))]
    own_abbreviation = bool(p) and len(gsub("[^A-Z]", "", p[0])) >= 2
    p_low = [x.lower() for x in p]
    two = [p_low[0] + p_low[1]] if len(p_low) >= 2 else []
    later = [] if own_abbreviation else p_low[1:]
    return {
        "start": _unique_preserve([a.lower(), b.lower(), *two]),
        "later": _unique_preserve(x for x in later if len(gsub("[^a-z]", "", x)) >= 2),
    }


def _resolve_paper(paper: Any, pid: str | None) -> Any:
    from metacheck.papers.model import PaperList, is_paper, is_paper_list

    if is_paper(paper):
        return paper
    if is_paper_list(paper) and pid is not None and not is_missing(pid):
        if isinstance(paper, PaperList):
            try:
                return paper[pid]
            except KeyError:
                return None
        if isinstance(paper, Mapping):
            return paper.get(pid)
        for p in paper:
            if getattr(p, "paper_id", None) == pid:
                return p
    return None


def _paper_text_vector(p: Any) -> list[str]:
    import pandas as pd

    from metacheck.papers.model import is_paper

    if not is_paper(p):
        return []
    txt_df = p.get("text")
    if not isinstance(txt_df, pd.DataFrame) or len(txt_df) == 0 or "text" not in txt_df.columns:
        return []
    return [s for v in txt_df["text"] if (s := as_str(v)) is not None]


def _ensure_string_col(df: pd.DataFrame, col: str) -> list[str | None]:
    if col not in df.columns:
        return [None] * len(df)
    return [None if is_missing(v) else as_str(v) for v in df[col]]


def _scale_names_from_text(
    groups: pd.DataFrame | None,
    columns_df: pd.DataFrame | None = None,
    paper: Any = None,
) -> pd.DataFrame | None:
    """Name unnamed scale sets from abbreviations defined in the paper.

    Port of ``R/scale-names.R::.scale_names_from_text()``. Never mutates
    *groups*; fills ``scale``, ``confidence`` (``"high"``) and ``scale_source``
    (``"manuscript"``) on a copy.
    """
    import pandas as pd

    if groups is None:
        return None
    out = groups.copy()
    if len(out) == 0 or paper is None:
        return out

    scales = _ensure_string_col(out, "scale")
    confs = _ensure_string_col(out, "confidence")
    sources = _ensure_string_col(out, "scale_source")

    pid_of: dict[str, str | None] = {}
    if (
        columns_df is not None
        and "source_file" in columns_df.columns
        and "paper_id" in columns_df.columns
    ):
        for sf, pid in zip(columns_df["source_file"], columns_df["paper_id"], strict=True):
            sfs = as_str(sf)
            if sfs is not None:
                pid_of.setdefault(sfs, as_str(pid))

    defs_cache: dict[str, pd.DataFrame] = {}

    def defs_for(file: str | None) -> pd.DataFrame:
        pid = pid_of.get(file) if file is not None else None
        key = pid if pid is not None and not is_missing(pid) else "(no paper id)"
        if key not in defs_cache:
            p = _resolve_paper(paper, pid)
            defs_cache[key] = _text_acronym_definitions(_paper_text_vector(p))
        return defs_cache[key]

    source_files = [as_str(v) for v in out["source_file"]]
    col_lists = out["columns"].tolist()

    for i in range(len(out)):
        if scales[i] is not None and scales[i] != "":
            continue
        defs = defs_for(source_files[i])
        if len(defs) == 0:
            continue
        cols = [str(c) for c in col_lists[i]]
        if not cols:
            continue
        parts = [_column_name_parts(c) for c in cols]
        def_bases = [str(v).lower() for v in defs["base"]]
        def_whole = [gsub("[^A-Za-z]", "", str(v)).lower() for v in defs["abbreviation"]]
        def_names = [as_str(v) for v in defs["name"]]

        hits: list[int] = []
        for j in range(len(defs)):
            keys = _unique_preserve([def_bases[j], def_whole[j]])
            keys_set = set(keys)
            keys_later = {k for k in keys if len(gsub("[^a-z]", "", k)) >= 3}
            matched_cols = sum(
                1
                for p in parts
                if any(k in p["start"] for k in keys_set)
                or any(k in p["later"] for k in keys_later)
            )
            if matched_cols / len(parts) > 0.5:
                hits.append(j)
        if not hits:
            continue
        name = _acronym_pick_name([def_names[j] for j in hits])
        if name is None:
            continue

        hit_keys = _unique_preserve([*(def_bases[j] for j in hits), *(def_whole[j] for j in hits)])
        stem = _common_start(cols)
        stem_low = stem.lower()
        prefix_keys = [k for k in hit_keys if stem_low.startswith(k)]
        if prefix_keys:
            after = stem[max(len(k) for k in prefix_keys) :]
        else:
            m = compile_r(rf"(?<![a-z])({'|'.join(hit_keys)})(?![a-z])", perl=True).search(stem_low)
            after = stem[m.end() :] if m is not None else ""
        if after:
            sub_words = _column_name_words(after)
            if sub_words:
                name = f"{name}: {' '.join(sub_words)}"

        scales[i] = name
        confs[i] = "high"
        sources[i] = "manuscript"

    out["scale"] = pd.Series(
        [pd.NA if v is None else v for v in scales], dtype="string", index=out.index
    )
    out["confidence"] = pd.Series(
        [pd.NA if v is None else v for v in confs], dtype="string", index=out.index
    )
    out["scale_source"] = pd.Series(
        [pd.NA if v is None else v for v in sources], dtype="string", index=out.index
    )
    return out


def _scale_items_scored_correct(
    cols: str | Sequence[str],
    source_file: str,
    columns_df: pd.DataFrame | None,
    labels_df: pd.DataFrame | None = None,
) -> bool:
    """Whether a scale's items are 0/1 answers scored correct or incorrect.

    Port of ``R/scale-names.R::.scale_items_scored_correct()``.
    """
    col_list = [cols] if isinstance(cols, str) else [str(c) for c in cols]
    if (
        len(col_list) < 2
        or columns_df is None
        or len(columns_df) == 0
        or not all(k in columns_df.columns for k in ("source_file", "column_name", "min", "max"))
    ):
        return False

    ckey: dict[tuple[str | None, str | None], int] = {}
    for idx, (sf, cn) in enumerate(
        zip(columns_df["source_file"], columns_df["column_name"], strict=True)
    ):
        ckey.setdefault((as_str(sf), as_str(cn)), idx)

    matched_i: list[int] = []
    for c in col_list:
        pos = ckey.get((source_file, c))
        if pos is None:
            return False
        matched_i.append(pos)

    mins = [as_float(columns_df["min"].iat[idx]) for idx in matched_i]
    maxs = [as_float(columns_df["max"].iat[idx]) for idx in matched_i]
    if (
        any(v is None or math.isnan(v) for v in mins)
        or any(v is None or math.isnan(v) for v in maxs)
        or any(v < 0 for v in mins if v is not None)
        or any(v > 1 for v in maxs if v is not None)
        or not any(v == 1 for v in maxs if v is not None)
    ):
        return False

    acc_re = compile_r("^(acc|corr)")
    n_by_name = 0
    for c in col_list:
        parts = strsplit(gsub("([a-z])([A-Z])", r"\1_\2", c).lower(), "[^a-z]+")
        if any(acc_re.search(p) is not None for p in parts):
            n_by_name += 1
    if n_by_name / len(col_list) > 0.5:
        return True

    if (
        labels_df is None
        or len(labels_df) == 0
        or not all(k in labels_df.columns for k in ("source_file", "column_name"))
    ):
        return False

    lkey: dict[tuple[str | None, str | None], int] = {}
    for idx, (sf, cn) in enumerate(
        zip(labels_df["source_file"], labels_df["column_name"], strict=True)
    ):
        lkey.setdefault((as_str(sf), as_str(cn)), idx)

    matched_j = [lpos for c in col_list if (lpos := lkey.get((source_file, c))) is not None]
    if not matched_j:
        return False
    word_re = compile_r(r"\b(correct|incorrect|right|wrong)\b", ignore_case=True)
    for field_name in ("label", "question", "value_labels"):
        if field_name not in labels_df.columns:
            continue
        series = labels_df[field_name]
        for idx in matched_j:
            txt = as_str(series.iat[idx])
            if txt is not None and word_re.search(txt) is not None:
                return True
    return False


def _column_name_words(stem: str | None) -> list[str]:
    """Title-cased English words extracted from the common start of column names.

    Port of ``R/scale-names.R::.column_name_words()``.
    """
    if is_missing(stem) or not str(stem) or _en_us_words() is None:
        return []
    raw = strsplit(gsub("([a-z])([A-Z])", r"\1_\2", str(stem)), "[^A-Za-z]+")
    w = [x for x in raw if x and x.lower() not in _COLUMN_NAME_GENERIC_WORDS]
    if (
        not w
        or not any(len(x) >= 4 for x in w)
        or any(len(x) < 3 for x in w)
        or all(x == x.upper() for x in w)
        or not all(_is_en_us_word(x) for x in w)
    ):
        return []
    return [x if x == x.upper() else x[0].upper() + x[1:].lower() for x in w]


def _scale_names_from_columns(groups: pd.DataFrame | None) -> pd.DataFrame | None:
    """Name unnamed scale sets from the English words at the start of their column names.

    Port of ``R/scale-names.R::.scale_names_from_columns()``. Never mutates
    *groups*; fills ``scale``, ``confidence`` (``"low"``) and ``scale_source``
    (``"column_names"``) on a copy.
    """
    import pandas as pd

    if groups is None:
        return None
    out = groups.copy()
    if len(out) == 0 or _en_us_words() is None:
        return out

    scales = _ensure_string_col(out, "scale")
    confs = _ensure_string_col(out, "confidence")
    sources = _ensure_string_col(out, "scale_source")
    col_lists = out["columns"].tolist()

    for i in range(len(out)):
        if scales[i] is not None and scales[i] != "":
            continue
        cols = [str(c) for c in col_lists[i]]
        w = _column_name_words(_common_start(cols))
        if not w:
            continue
        scales[i] = " ".join(w)
        confs[i] = "low"
        sources[i] = "column_names"

    out["scale"] = pd.Series(
        [pd.NA if v is None else v for v in scales], dtype="string", index=out.index
    )
    out["confidence"] = pd.Series(
        [pd.NA if v is None else v for v in confs], dtype="string", index=out.index
    )
    out["scale_source"] = pd.Series(
        [pd.NA if v is None else v for v in sources], dtype="string", index=out.index
    )
    return out


def _llm(**kwargs: Any) -> Any:
    """Call :func:`metacheck.llm.core.llm` (hookable in tests)."""
    from metacheck.llm.core import llm

    return llm(**kwargs)


def _llm_use() -> bool:
    """Call :func:`metacheck.llm.core.llm_use` (hookable in tests)."""
    from metacheck.llm.core import llm_use

    return bool(llm_use())


def _llm_model() -> Any:
    """Call :func:`metacheck.llm.core.llm_model` (hookable in tests)."""
    from metacheck.llm.core import llm_model

    return llm_model()


def _scale_names_llm(
    groups: pd.DataFrame | None,
    columns_df: pd.DataFrame | None,
    labels_df: pd.DataFrame | None,
    paper: Any,
    model: Any = None,
    params: Mapping[str, Any] | None = None,
    max_calls: int = 40,
) -> pd.DataFrame | None:
    """Name remaining scale sets with an LLM, grounded in the manuscript text.

    Port of ``R/scale-names.R::.scale_names_llm()``. Never mutates *groups*;
    returns a copy with ``scale``, ``confidence`` and ``scale_source`` filled in
    and ``out.attrs["llm_answers"]`` storing per-file requests and responses.
    """
    import pandas as pd

    from metacheck.datacheck.files import _strip_llm_wrapper
    from metacheck.llm.types import type_array, type_enum, type_object, type_string
    from metacheck.modules._codebook import _scale_description_sentences, _scale_prefix_sentences
    from metacheck.papers.model import is_paper

    if groups is None:
        return None
    out = groups.copy()
    if len(out) == 0 or not _llm_use():
        return out

    scales = _ensure_string_col(out, "scale")
    confs = _ensure_string_col(out, "confidence")
    sources = _ensure_string_col(out, "scale_source")

    todo = [
        i
        for i in range(len(out))
        if scales[i] is None or scales[i] == "" or sources[i] not in _FIXED_SCALE_SOURCES
    ]
    if not todo:
        out["scale"] = pd.Series(
            [pd.NA if v is None else v for v in scales], dtype="string", index=out.index
        )
        out["confidence"] = pd.Series(
            [pd.NA if v is None else v for v in confs], dtype="string", index=out.index
        )
        out["scale_source"] = pd.Series(
            [pd.NA if v is None else v for v in sources], dtype="string", index=out.index
        )
        return out

    cdf = columns_df if columns_df is not None else pd.DataFrame()
    ldf = labels_df if labels_df is not None else pd.DataFrame()

    ckey: dict[tuple[str | None, str | None], int] = {}
    if len(cdf) > 0 and all(k in cdf.columns for k in ("source_file", "column_name")):
        for idx, (sf, cn) in enumerate(zip(cdf["source_file"], cdf["column_name"], strict=True)):
            ckey.setdefault((as_str(sf), as_str(cn)), idx)

    lkey: dict[tuple[str | None, str | None], int] = {}
    if len(ldf) > 0 and all(k in ldf.columns for k in ("source_file", "column_name")):
        for idx, (sf, cn) in enumerate(zip(ldf["source_file"], ldf["column_name"], strict=True)):
            lkey.setdefault((as_str(sf), as_str(cn)), idx)

    pid_of: dict[str, str | None] = {}
    if all(k in cdf.columns for k in ("source_file", "paper_id")):
        for sf, pid in zip(cdf["source_file"], cdf["paper_id"], strict=True):
            sfs = as_str(sf)
            if sfs is not None:
                pid_of.setdefault(sfs, as_str(pid))

    type_spec = type_object(
        sets=type_array(
            type_object(
                id=type_string("The set's id, exactly as given (S1, S2, ...)."),
                name=type_string(
                    "The instrument's full name as the paper or the item wording gives it; else a short "
                    "name of what the items measure, made only of whole words in the item wording or "
                    "the column names. Empty when neither gives one."
                ),
                subscale=type_string(
                    "When the set is one subscale of the instrument, the subscale's name; else empty."
                ),
                named_in=type_enum(
                    ["paper", "item wording", "column names", "none"],
                    "Where the name comes from.",
                ),
                confidence=type_enum(
                    ["high", "medium", "low"],
                    "How sure the name is.",
                ),
            )
        )
    )

    resolved_model = _llm_model() if model is None else model
    call_params = dict(params) if params is not None else {}

    source_files = [as_str(v) for v in out["source_file"]]
    col_lists = out["columns"].tolist()
    prefixes_col = (
        [as_str(v) for v in out["prefix"]] if "prefix" in out.columns else [None] * len(out)
    )

    has_cdf_min = "min" in cdf.columns
    has_cdf_max = "max" in cdf.columns
    has_ldf_label = "label" in ldf.columns
    has_ldf_question = "question" in ldf.columns

    def column_like(x: str, cols: Sequence[str]) -> bool:
        tok = strsplit(x.lower(), "[,;:/ ]+")
        num_cols = {c.lower() for c in cols if grepl("[0-9]", c)}
        return "_" in x or any(t in num_cols for t in tok)

    def plain(x: str) -> str:
        return str(trimws(gsub("[^a-z0-9]+", " ", x.lower())))

    n_calls = 0
    answers: dict[str, dict[str, Any]] = {}
    defs_cache: dict[str, pd.DataFrame] = {}

    todo_files = _unique_preserve(sf for i in todo if (sf := source_files[i]) is not None)
    for f in todo_files:
        if n_calls >= max_calls:
            break
        rows = [i for i in todo if source_files[i] == f]
        ids = [f"S{k + 1}" for k in range(len(rows))]
        descs: list[str] = []
        for k, r_idx in enumerate(rows):
            cols = [str(c) for c in col_lists[r_idx]]
            matched_i = [ckey[(f, c)] for c in cols if (f, c) in ckey]
            mins = (
                [
                    v
                    for idx in matched_i
                    if (v := as_float(cdf["min"].iat[idx])) is not None and math.isfinite(v)
                ]
                if has_cdf_min
                else []
            )
            maxs = (
                [
                    v
                    for idx in matched_i
                    if (v := as_float(cdf["max"].iat[idx])) is not None and math.isfinite(v)
                ]
                if has_cdf_max
                else []
            )
            range_txt = (
                f"{as_character(min(mins))} to {as_character(max(maxs))}"
                if mins and maxs
                else "not numbers"
            )
            wordings: list[str] = []
            for c in cols:
                lidx = lkey.get((f, c))
                if lidx is None:
                    continue
                lbl = as_str(ldf["label"].iat[lidx]) if has_ldf_label else None
                q = as_str(ldf["question"].iat[lidx]) if has_ldf_question else None
                txt_w = lbl if (lbl is not None and lbl != "") else q
                if txt_w is not None and txt_w != "":
                    wordings.append(txt_w[:150])
            wordings = _unique_preserve(wordings)
            cols_txt = ", ".join(cols[:15]) + (", ..." if len(cols) > 15 else "")
            wording_txt = f"; item wording: {' | '.join(wordings[:5])}" if wordings else ""
            descs.append(
                f"- {ids[k]}: {len(cols)} columns: {cols_txt}; answers {range_txt}{wording_txt}"
            )

        pid = pid_of.get(f)
        p = _resolve_paper(paper, pid)
        pkey = pid if pid is not None and not is_missing(pid) else "(no paper id)"
        if pkey not in defs_cache:
            defs_cache[pkey] = _text_acronym_definitions(_paper_text_vector(p))
        defs = defs_cache[pkey]

        prefixes = _unique_preserve(
            pr for r_idx in rows if (pr := prefixes_col[r_idx]) is not None and pr != ""
        )
        sents = (
            _unique_preserve(
                [
                    *_scale_prefix_sentences(p, prefixes),
                    *_scale_description_sentences(p, max_sent=80),
                ]
            )[:80]
            if is_paper(p)
            else []
        )
        sents_block = (
            "\n\nSentences from the paper:\n" + "\n".join(f"- {s}" for s in sents)
            if sents
            else "\n\n(No sentences from the paper.)"
        )
        text_in = "Sets in this data file:\n" + "\n".join(descs) + sents_block
        n_calls += 1
        try:
            resp = _llm(
                text=pd.DataFrame({"text": [text_in]}),
                text_col="text",
                system_prompt=_SCALE_NAMES_LLM_PROMPT,
                type=type_spec,
                model=resolved_model,
                params=call_params,
                phase="Naming scales",
            )
        except Exception:
            resp = None
        resp = _strip_llm_wrapper(resp, "sets")
        answers[f] = {"request": text_in, "answer": resp}

        sent_text = f" {plain(text_in)} "

        def in_text(x: str, _sent: str = sent_text) -> bool:
            core = plain(sub(r"\s*[(\[][^)\]]*[)\]]?\s*$", "", x, perl=True))
            return bool(core) and f" {core} " in _sent

        if (
            resp is None
            or not isinstance(resp, pd.DataFrame)
            or len(resp) == 0
            or "id" not in resp.columns
        ):
            continue
        resp_ids = [trimws(as_str(v) or "") for v in resp["id"]]
        for k, r_idx in enumerate(rows):
            try:
                match_pos = resp_ids.index(ids[k])
            except ValueError:
                continue

            def val(
                col_name: str,
                _pos: int = match_pos,
                _resp: pd.DataFrame = resp,
            ) -> str:
                if col_name not in _resp.columns:
                    return ""
                v = as_str(_resp[col_name].iat[_pos])
                return trimws(v) if v is not None else ""

            cols = [str(c) for c in col_lists[r_idx]]
            nm = val("name")
            named_in = val("named_in").lower()
            if (
                not nm
                or nm.lower() in ("unknown", "unclear", "none", "na")
                or named_in.startswith("none")
                or column_like(nm, cols)
            ):
                continue
            from_paper = named_in.startswith("paper")
            if from_paper and not in_text(nm):
                continue
            full = _acronym_expand_name(nm, defs)
            if full is not None and full != nm:
                nm = full
                from_paper = True
            sub_nm = val("subscale")
            if sub_nm and in_text(sub_nm) and not column_like(sub_nm, cols) and sub_nm not in nm:
                nm = f"{nm}: {sub_nm}"
            cf = val("confidence").lower()
            scales[r_idx] = nm
            confs[r_idx] = cf if cf in ("high", "medium", "low") else "medium"
            sources[r_idx] = "manuscript" if from_paper else "self_generated"

    out["scale"] = pd.Series(
        [pd.NA if v is None else v for v in scales], dtype="string", index=out.index
    )
    out["confidence"] = pd.Series(
        [pd.NA if v is None else v for v in confs], dtype="string", index=out.index
    )
    out["scale_source"] = pd.Series(
        [pd.NA if v is None else v for v in sources], dtype="string", index=out.index
    )
    out.attrs["llm_answers"] = answers
    return out
