"""Qualtrics survey-definition (``.qsf``) parsing (part of :mod:`metacheck.datacheck.columns`).

Port of the ``.qsf`` section of ``R/data_check_helpers.R``: ``parse_qsf()``
and its helpers. A ``.qsf`` is JSON; the question elements (``Element ==
"SQ"``) carry the wording and response options, and the exported data column
names are reconstructed from ``DataExportTag`` / ``ChoiceDataExportTags``.

JSON is parsed as ``jsonlite::fromJSON(simplifyVector = FALSE)`` does: objects
are ordered ``(key, value)`` pairs (:class:`_JsonObject`), read by exact
name (R's ``opt$Display`` also finds a lone ``DisplayLogic``: D81).
"""

from __future__ import annotations

import math
import os
from pathlib import Path
from typing import Any, cast

import pandas as pd

from metacheck._r.base import slashed, trimws
from metacheck._r.frames import bind_rows
from metacheck._r.regex import grepl, gsub
from metacheck._values import as_float
from metacheck.datacheck._columns_labels import (
    _chr,
    _encode_value_labels,
    _json_loads,
    _json_scalar_chr,
    _JsonObject,
    _tolower,
    chr_frame,
)

#: R's NULL for an argument that was not passed (distinct from NA, ``None``)
_NULL = object()


def _member(x: Any, name: str) -> Any:
    """The value of the first member called *name* in a parsed QSF object, else ``None``.

    :func:`metacheck._values.field` reads mappings; a QSF object is a
    :class:`_JsonObject` (its pairs, duplicate names kept), so it needs this
    lookup. Names match exactly; ``""`` and anything that is not an object
    give ``None``.
    """
    if isinstance(x, _JsonObject) and name != "":
        for k, v in x:
            if k == name:
                return v
    return None


_RESERVED = frozenset({
    "if", "else", "repeat", "while", "function", "for", "next", "break", "TRUE", "FALSE",
    "NULL", "Inf", "NaN", "NA", "NA_integer_", "NA_real_", "NA_character_", "NA_complex_",
    "in", "...",
})  # fmt: skip


def _is_syntactic(name: str) -> bool:
    """R's ``isValidName()``: may *name* appear unquoted in deparsed code?"""
    if name in _RESERVED or name == "":
        return False
    if name.startswith("..") and name[2:].isdigit():
        return False
    first = name[0]
    if not (first.isalpha() or first == "."):
        return False
    if first == "." and len(name) > 1 and name[1].isdigit():
        return False
    return all(c.isalnum() or c in "._" for c in name)


_DEPARSE_ESCAPES = {'"': '\\"', "\\": "\\\\", "\n": "\\n", "\t": "\\t", "\r": "\\r",
                    "\a": "\\a", "\b": "\\b", "\f": "\\f", "\v": "\\v"}  # fmt: skip


def _deparse(x: Any) -> str:
    """``deparse1line(x)`` (R's SIMPLEDEPARSE) of a jsonlite ``simplifyVector = FALSE`` value."""
    if x is None:
        return "NULL"
    if isinstance(x, _JsonObject):
        parts = [_deparse(v) if k == "" else
                 f"{k if _is_syntactic(k) else '`' + k + '`'} = {_deparse(v)}" for k, v in x]  # fmt: skip
        return "list(" + ", ".join(parts) + ")"
    if isinstance(x, list):
        return "list(" + ", ".join(_deparse(v) for v in x) + ")"
    if isinstance(x, str):
        out = []
        for ch in x:
            esc = _DEPARSE_ESCAPES.get(ch)
            if esc is not None:
                out.append(esc)
            elif ord(ch) < 0x20 or ord(ch) == 0x7F:
                out.append(f"\\{ord(ch):03o}")
            else:
                out.append(ch)
        return '"' + "".join(out) + '"'
    return _json_scalar_chr(x) or "NA"


def _as_character(x: Any) -> list[str | None]:
    """R ``as.character(x)`` of a jsonlite value (a list deparses non-string elements)."""
    if x is None:
        return []
    if isinstance(x, list):
        vals = x.values_() if isinstance(x, _JsonObject) else x
        return [v if isinstance(v, str) else _deparse(v) for v in vals]
    return [_json_scalar_chr(x)]


def _as_chr1(x: Any) -> str | None:
    """``as.character(x)[1]`` of a jsonlite value."""
    chars = _as_character(x)
    return chars[0] if chars else None


def _scalar(v: list[bool | None], what: str = "logical(1)") -> bool | None:
    """A logical vector used by ``&&`` / ``||``: length 1, else NA (0) or an error (> 1)."""
    if len(v) > 1:
        raise ValueError(f"'length = {len(v)}' in coercion to '{what}'")
    return v[0] if v else None


def _if(cond: bool | None) -> bool:
    """R ``if (cond)``: an NA condition is an error."""
    if cond is None:
        raise ValueError("missing value where TRUE/FALSE needed")
    return cond


def _qsf_strip_html(x: Any) -> str | None:
    """Port of ``.qsf_strip_html()``: Qualtrics display HTML -> plain text (``None`` = NA)."""
    if x is None or (isinstance(x, list) and len(x) == 0):
        return None
    s = _as_chr1(x)
    if s is None:
        return None
    s = gsub("<[^>]+>", " ", s)
    s = s.replace("&nbsp;", " ").replace("&amp;", "&").replace("&lt;", "<").replace("&gt;", ">")
    s = gsub("[[:space:]]+", " ", s)
    s = trimws(s)
    return s if s != "" else None


def _unlist_first(d: Any) -> Any:
    """``unlist(d, use.names = FALSE)[1]``: leaves coerced to their common type."""
    leaves: list[Any] = []
    stack = [d]
    while stack:
        v = stack.pop()
        if isinstance(v, list):
            stack.extend(reversed(v.values_() if isinstance(v, _JsonObject) else v))
        elif v is not None:
            leaves.append(v)
    if not leaves:
        return None
    first = leaves[0]
    if any(isinstance(v, str) for v in leaves):
        return first if isinstance(first, str) else _json_scalar_chr(first)
    if any(isinstance(v, float) or (isinstance(v, int) and not isinstance(v, bool)
           and not -2147483647 <= v <= 2147483647) for v in leaves):  # fmt: skip
        return float(first)
    if any(not isinstance(v, bool) for v in leaves):
        return int(first)
    return first


def _qsf_option_display(opt: Any) -> str | None:
    """Port of ``.qsf_option_display()``: the display text of a Choices/Answers option."""
    d = _member(opt, "Display")
    if d is None:
        d = _member(opt, "display")
    if isinstance(d, list):
        d = _unlist_first(d)
    return _qsf_strip_html(d)


def _qsf_value_labels(opts: Any) -> str | None:
    """Port of ``.qsf_value_labels()``: an option list (code -> option) as value-labels JSON."""
    if opts is None or (isinstance(opts, list) and len(opts) == 0):
        return None
    if isinstance(opts, _JsonObject):
        codes: Any = opts.names()
        values = opts.values_()
    elif isinstance(opts, list):
        codes, values = None, list(opts)
    else:
        codes, values = None, [opts]
    labels = [_qsf_option_display(o) for o in values]
    return _encode_value_labels(codes, labels)


def _qsf_export_col(tag: Any, choice_tag: Any, code: Any) -> str:
    """Port of ``.qsf_export_col()``: the export column name of one matrix choice."""
    tag_s = _chr(tag)
    t = None if tag_s is None else trimws(tag_s)
    tp = "NA" if t is None else t  # paste0(NA, "_") is "NA_"
    ct0 = _chr(choice_tag)
    if ct0 is not None and ct0 != "":
        ct: str = trimws(ct0)
        if _tolower(ct).startswith(_tolower(tp + "_")) or (
            t is not None and _tolower(ct) == _tolower(t)
        ):
            return ct
        if grepl(r"[A-Za-z].*[._-]", ct, perl=True):
            return ct
        return f"{tp}_{ct}"
    return f"{tp}_{_chr(code)}"


def _and(lhs: list[bool], rest: bool) -> bool:
    """``if (lhs && rest)`` with a logical vector *lhs* and a scalar *rest*."""
    first = _scalar(lhs)  # type: ignore[arg-type]
    if first is False or not rest:
        return False
    return _if(first)


def _r_length(x: Any) -> int:
    if x is None:
        return 0
    if isinstance(x, list):
        return len(x)
    return 1


def parse_qsf(path: str | os.PathLike[str]) -> pd.DataFrame | None:
    """Parse a Qualtrics survey-definition file (``.qsf``) into codebook variables.

    Port of ``R/data_check_helpers.R::parse_qsf()``: one row per exported data
    column with the item wording (``label``), the question stem (``question``),
    the coded response options (``value_labels``) and the question's
    ``DataExportTag`` (``scale_group``); ``parse_method`` is ``"qsf"``.
    Returns ``None`` when the file is not a parseable QSF or has no questions.
    """
    p0 = Path(path)
    if not p0.exists():
        return None
    src = _basename(path)
    try:
        text = p0.read_bytes().decode("utf-8", "surrogateescape")
        # jsonlite parses (with a warning) past a UTF-8 byte-order mark
        j = _json_loads(text[1:] if text.startswith("\ufeff") else text)
    except (ValueError, OSError):
        return None
    if j is None:
        return None
    elements = _member(j, "SurveyElements")
    if elements is None:
        return None
    elist = elements.values_() if isinstance(elements, _JsonObject) else _as_list(elements)
    sq = [e for e in elist if _member(e, "Element") == "SQ"]
    if not sq:
        return None
    rows: list[pd.DataFrame] = []

    def add(
        var: str, label: Any, scale_group: Any, value_labels: Any = None, question: Any = _NULL
    ) -> None:
        v = trimws(var)
        if v == "":
            return
        q = label if question is _NULL else question
        rows.append(
            chr_frame(
                {
                    "codebook_variable": v,
                    "label": label,
                    "codebook_source": src,
                    "group": None,
                    "value_labels": value_labels,
                    "missing_values": None,
                    "question": q,
                    "coding_instructions": None,
                    "scale_group": scale_group,
                },
                1,
            )
        )

    for e in sq:
        p = _member(e, "Payload")
        if p is None:
            continue
        tag = _member(p, "DataExportTag")
        if tag is None:
            tag = _member(p, "QuestionID")
        if tag is None:
            continue
        # R: if (is.null(tag) || !nzchar(trimws(as.character(tag)))) next
        tag_chr = _as_character(tag)
        if _if(_scalar([trimws("NA" if c is None else c) == "" for c in tag_chr])):
            continue
        tag_s = trimws("NA" if tag_chr[0] is None else tag_chr[0])
        qtext = _qsf_strip_html(_member(p, "QuestionText"))
        qt = _member(p, "QuestionType")
        sel = _member(p, "Selector")
        qtype = _as_character(qt) if qt is not None else [""]
        selector = _as_character(sel) if sel is not None else [""]
        choices = _member(p, "Choices")
        answers = _member(p, "Answers")
        ctags = _member(p, "ChoiceDataExportTags")

        def export_col(code: str, _ctags: Any = ctags, _tag: str = tag_s) -> str:
            ct = None
            if isinstance(_ctags, list):
                v = _member(_ctags, code)
                if v is not None:
                    vchr = _as_character(v)
                    if _if(_scalar([trimws("NA" if c is None else c) != "" for c in vchr])):
                        ct = trimws("NA" if vchr[0] is None else vchr[0])
            return _qsf_export_col(_tag, ct, code)

        is_matrix = grepl("matrix", qtype, ignore_case=True)
        is_multi = grepl("MAVR|MACOL|MSB", selector, ignore_case=True)
        has_choices = choices is not None and _r_length(choices) > 0
        choice_names = choices.names() if isinstance(choices, _JsonObject) else []
        if _and(is_matrix, has_choices):
            vl = _qsf_value_labels(answers)
            for code in choice_names:
                stmt = _qsf_option_display(_member(choices, code))
                # an item without text takes the wording of the question
                add(export_col(code), qtext if stmt is None else stmt, tag_s, vl, question=qtext)
        elif _and(is_multi, has_choices):
            for code in choice_names:
                opt = _qsf_option_display(_member(choices, code))
                add(export_col(code), qtext if opt is None else opt, tag_s, question=qtext)
        elif has_choices:
            add(tag_s, qtext, tag_s, _qsf_value_labels(choices))
        else:
            add(tag_s, qtext, tag_s)
    if not rows:
        return None
    out = bind_rows(rows)
    out["parse_method"] = pd.Series(["qsf"] * len(out), dtype="string")
    return out


# -- LimeSurvey survey-structure (.lss) parsing --------------------------------
# A .lss is XML: a <document> with one element per database table (questions,
# subquestions, answers, groups, surveys, ...), each holding <fields> and <rows>.
# Up to LimeSurvey 3 the wording is in the tables themselves (columns `question`
# and `answer`, one row per language); from LimeSurvey 4 it is in the tables
# question_l10ns and answer_l10ns.

#: R: .lss_fixed_answers -- answer options LimeSurvey fixes for a question type
_LSS_FIXED_ANSWERS: dict[str, tuple[tuple[str, str], ...]] = {
    "5": tuple((str(i), str(i)) for i in range(1, 6)),
    "A": tuple((str(i), str(i)) for i in range(1, 6)),
    "B": tuple((str(i), str(i)) for i in range(1, 11)),
    "C": (("Y", "Yes"), ("U", "Uncertain"), ("N", "No")),
    "E": (("I", "Increase"), ("S", "Same"), ("D", "Decrease")),
    "G": (("F", "Female"), ("M", "Male")),
    "Y": (("Y", "Yes"), ("N", "No")),
    "M": (("Y", "Yes"),),
    "P": (("Y", "Yes"),),
}

_LssTable = list[dict[str, str | None]]


def _lss_table(doc: Any, name: str) -> _LssTable | None:
    """One table of a .lss as a list of rows (field -> text); ``None`` without rows."""
    rows = doc.xpath(f"/document/{name}/rows/row")
    if not rows:
        return None
    fields = [f.text or "" for f in doc.xpath(f"/document/{name}/fields/fieldname")]
    if not fields:
        return None
    out: _LssTable = []
    for row in rows:
        rec: dict[str, str | None] = {}
        for f in fields:
            el = row.find(f) if f and "/" not in f else None
            rec[f] = None if el is None else "".join(el.itertext())
        out.append(rec)
    return out


def _lss_language(tab: _LssTable | None, lang: str | None) -> _LssTable | None:
    """The rows of one language; all rows when the table has no language column."""
    if tab is None or "language" not in tab[0]:
        return tab
    keep = [r for r in tab if r.get("language") == lang]
    if not keep:
        first = tab[0].get("language")
        keep = [r for r in tab if r.get("language") == first]
    return keep


def _lss_num(v: str | None) -> float:
    """``as.numeric()`` of a field (NaN for NA), for ordering."""
    f = as_float(v)
    return math.nan if f is None else f


def _lss_order(rows: _LssTable, *keys: Any) -> _LssTable:
    """``rows[order(...)]``: stable, NA last, by the numeric *keys* (functions of a row)."""

    def key(r: dict[str, str | None]) -> tuple[Any, ...]:
        out: list[Any] = []
        for k in keys:
            v = k(r)
            out.extend((v != v, 0.0 if v != v else v))
        return tuple(out)

    return sorted(rows, key=key)


def parse_lss(path: str | os.PathLike[str]) -> pd.DataFrame | None:
    """Parse a LimeSurvey survey-structure file (``.lss``) into codebook variables.

    Port of ``R/data_check_helpers.R::parse_lss()``: one row per data column the
    export would produce, in the same form as :func:`parse_qsf` (``parse_method``
    ``"lss"``), with the wording in the survey's base language. A question without
    subquestions is its code; one with subquestions gives ``<code>_<subquestion>``;
    an array with two axes ``<code>_<row>_<column>``; a dual-scale array
    ``<code>_<row>_0`` and ``_1``; a ranking ``<code>_1``, ``<code>_2``, ...; the text
    field of "Other" ``<code>_other`` and a comment ``<code>_comment`` or
    ``<code>_<subquestion>comment``. ``None`` when the file is not a LimeSurvey survey
    or has no questions.
    """
    from lxml import etree

    p0 = Path(path)
    if not p0.exists():
        return None
    src = _basename(path)
    try:
        doc = etree.parse(os.fspath(p0), etree.XMLParser(resolve_entities=False, huge_tree=True))
    except (etree.XMLSyntaxError, OSError, ValueError):
        return None
    doctype = doc.xpath("string(/document/LimeSurveyDocType)")
    if doctype != "Survey" or not doc.xpath("/document/LimeSurveyDocType"):
        return None
    q = _lss_table(doc, "questions")
    if q is None or not all(k in q[0] for k in ("qid", "type", "title")):
        return None
    sq = _lss_table(doc, "subquestions")
    ans = _lss_table(doc, "answers")

    def first_text(xpath: str) -> str | None:
        el = cast("list[Any]", doc.xpath(xpath))
        return "".join(el[0].itertext()) if el else None

    lang = first_text("/document/surveys/rows/row/language")
    if lang is None or lang == "":
        lang = first_text("/document/languages/language")
    q = _lss_language(q, lang) or []
    sq = _lss_language(sq, lang)
    ans = _lss_language(ans, lang)
    q_l10n = _lss_language(_lss_table(doc, "question_l10ns"), lang)
    a_l10n = _lss_language(_lss_table(doc, "answer_l10ns"), lang)

    def l10n(tab: _LssTable | None, key: str, field: str) -> dict[str | None, str | None]:
        out: dict[str | None, str | None] = {}
        for r in tab or []:
            out.setdefault(r.get(key), r.get(field))
        return out

    q_words = l10n(q_l10n, "qid", "question")

    def wording(tab: _LssTable | None) -> _LssTable | None:
        if tab is None:
            return None
        has_q = "question" in tab[0]
        return [
            {
                **r,
                "question": _qsf_strip_html(
                    r.get("question") if has_q else q_words.get(r.get("qid"))
                ),
            }
            for r in tab
        ]

    q = wording(q) or []
    sq = wording(sq)
    if ans is not None:
        has_a = "answer" in ans[0]
        a_words = l10n(a_l10n, "aid", "answer") if "aid" in ans[0] else {}
        ans = [
            {
                **r,
                "answer": _qsf_strip_html(r.get("answer") if has_a else a_words.get(r.get("aid"))),
            }
            for r in ans
        ]

    # very old files keep the subquestions in the table of questions
    if q and "parent_qid" in q[0]:
        subs = [r for r in q if r.get("parent_qid") not in ("0", "", None)]
        if subs:
            sq = (sq or []) + subs
        q = [r for r in q if r.get("parent_qid") in ("0", "", None)]
    if not q:
        return None

    # the order of the survey: the groups, then the questions in each
    grp = _lss_table(doc, "groups")
    if grp is not None and "gid" in grp[0] and "group_order" in grp[0]:
        g_ord = l10n(grp, "gid", "group_order")
        q = _lss_order(
            q,
            lambda r: _lss_num(g_ord.get(r.get("gid"))) if r.get("gid") in g_ord else math.nan,
            lambda r: _lss_num(r.get("question_order")),
        )
    else:
        q = _lss_order(q, lambda r: _lss_num(r.get("question_order")))

    def scale_ok(r: dict[str, str | None], scale: int) -> bool:
        sc = _lss_num(r.get("scale_id"))
        return sc == scale or (scale == 0 and sc != sc)

    def subs_of(qid: str | None, scale: int | None = None) -> _LssTable:
        if sq is None:
            return []
        s = [r for r in sq if r.get("parent_qid") == qid]
        if scale is not None:
            s = [r for r in s if scale_ok(r, scale)]
        return _lss_order(s, lambda r: _lss_num(r.get("question_order")))

    def answers_of(qid: str | None, qtype: str | None, scale: int = 0) -> str | None:
        fixed = _LSS_FIXED_ANSWERS.get(qtype or "")
        if fixed is not None:
            return _encode_value_labels([c for c, _ in fixed], [v for _, v in fixed])
        if ans is None:
            return None
        a = [r for r in ans if r.get("qid") == qid and scale_ok(r, scale)]
        if not a:
            return None
        a = _lss_order(a, lambda r: _lss_num(r.get("sortorder")))
        return _encode_value_labels([r.get("code") for r in a], [r.get("answer") for r in a])

    rows: list[dict[str, Any]] = []

    def add(
        var: str, label: str | None, scale_group: str, value_labels: str | None = None,
        question: Any = _NULL,
    ) -> None:  # fmt: skip
        v = var.strip(" \t\r\n")
        if v == "":
            return
        q_ = None if question is _NULL else question
        rows.append(
            {
                "codebook_variable": v,
                "label": q_ if label is None or label == "" else label,
                "codebook_source": src,
                "group": None,
                "value_labels": value_labels,
                "missing_values": None,
                "question": label if question is _NULL else question,
                "coding_instructions": None,
                "scale_group": scale_group,
            }
        )

    for r in q:
        qtype = r.get("type")
        tag = (r.get("title") or "").strip(" \t\r\n")
        qid = r.get("qid")
        qtext = r.get("question")
        if tag == "" or r.get("title") is None or qtype == "X":  # X shows text only
            continue
        if qtype in ("A", "B", "C", "E", "F", "H", "M", "P", "Q", "K"):
            # one column per subquestion; the answers are shared
            s = subs_of(qid)
            vl = None if qtype in ("Q", "K") else answers_of(qid, qtype)
            for k in s:
                add(f"{tag}_{_na_text(k.get('title'))}", k.get("question"), tag, vl, question=qtext)
                if qtype == "P":
                    add(f"{tag}_{_na_text(k.get('title'))}comment", k.get("question"), tag,
                        question=qtext)  # fmt: skip
            if not s:
                add(tag, qtext, tag, vl)
        elif qtype in (":", ";"):
            # an array with two axes: a column per row and column of the array
            sy = subs_of(qid, 0)
            sx = subs_of(qid, 1)
            for y in sy:
                if not sx:
                    add(f"{tag}_{_na_text(y.get('title'))}", y.get("question"), tag, question=qtext)
                for x in sx:
                    words = [w for w in (y.get("question"), x.get("question")) if w is not None]
                    add(f"{tag}_{_na_text(y.get('title'))}_{_na_text(x.get('title'))}",
                        ": ".join(words), tag, question=qtext)  # fmt: skip
        elif qtype == "1":
            # a dual-scale array: two columns per subquestion, each with its answers
            for k in subs_of(qid):
                for scale in (0, 1):
                    add(f"{tag}_{_na_text(k.get('title'))}_{scale}", k.get("question"), tag,
                        answers_of(qid, qtype, scale), question=qtext)  # fmt: skip
        elif qtype == "R":
            # a ranking: a column per rank, each holding the code of an answer
            vl = answers_of(qid, qtype)
            n = 0 if ans is None else sum(1 for a in ans if a.get("qid") == qid)
            if not n:
                n = len(subs_of(qid))
            for rank in range(1, n + 1):
                add(f"{tag}_{rank}", qtext, tag, vl)
            if not n:
                add(tag, qtext, tag, vl)
        else:
            # one column: text, number, date, or one answer from a list
            add(tag, qtext, tag, answers_of(qid, qtype))
            if qtype == "O":
                add(f"{tag}_comment", qtext, tag)
        # the text field of "Other"
        if r.get("other") == "Y":
            add(f"{tag}_other", qtext, tag)

    if not rows:
        return None
    out = chr_frame({k: [row[k] for row in rows] for k in rows[0]}, len(rows))
    out["parse_method"] = pd.Series(["lss"] * len(out), dtype="string")
    return out


def _na_text(v: str | None) -> str:
    """``paste0()`` of a field: a missing one is written "NA"."""
    return "NA" if v is None else v


def _as_list(x: Any) -> list[Any]:
    if isinstance(x, list):
        return list(x)
    return [x]


def _basename(path: str | os.PathLike[str]) -> str:
    """R ``basename()`` (trailing separators removed first)."""
    s = slashed(os.fspath(path)).rstrip("/")
    return s.rsplit("/", 1)[-1] if s else ""
