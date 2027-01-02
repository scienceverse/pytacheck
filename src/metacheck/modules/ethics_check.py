"""Ethics Approval Check (port of ``inst/modules/ethics_check.R``).

Whether a statement is expected is decided from where the paper's data came from
(:mod:`metacheck.modules._data_source`), which sentences are a statement is in
:mod:`metacheck.modules._ethics_statements`, and the question to a language model in
:mod:`metacheck.modules._ethics_llm`.
"""

from __future__ import annotations

import re
import warnings
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import pandas as pd

from metacheck._r.base import plural
from metacheck._r.frames import bind_rows
from metacheck._values import as_str
from metacheck.core.doc import Doc
from metacheck.core.errors import PytacheckWarning
from metacheck.module import module
from metacheck.modules import _ethics_llm
from metacheck.modules._data_source import COMMON_ENGLISH, _data_source
from metacheck.modules._ethics_statements import KINDS, ethics_kind
from metacheck.modules._paper_type import NO_LIVE_DATA, skipped_type, type_name
from metacheck.modules._patterns import has
from metacheck.papers.ids import resolve
from metacheck.papers.model import Paper, PaperList, is_paper_list
from metacheck.papers.tables import paper_table
from metacheck.text.search import search_doc, text_search

__all__ = ["ethics_check"]

#: modules whose results say something about where the data came from
_BEFORE = ("power", "stat_p_exact", "stat_check", "repo_check", "data_check", "prereg_check")
_NEED = ("own", "existing_records", "existing_unclear")
_LLM_SIGN = "the answer of a language model"
_PAID = "payment or a recruitment platform"


# the papers ----


def _search_doc(paper: Any) -> Doc:
    """The sentences of a paper, a paper list (also a plain list of papers) or a table.

    Raises R's errors for another type (``The paper argument doesn't seem to be ...``) and for a
    character vector.
    """
    doc, is_vector = search_doc(paper, tables=True)
    if is_vector:
        text_search(paper, ["ethics", "approval"])  # raises R's bind_rows() error
    if "text" in doc.missing:
        # a text table without a `text` column has no sentences to search (metacheck searches its
        # first column instead and fails, U102)
        doc = Doc.from_frame(doc.base_frame().iloc[0:0])
    return doc


def _paper_ids(paper: Any) -> list[str]:
    """The IDs of the papers, once each, in list order.

    metacheck uses ``paper_id(paper)`` (the ``info`` tables) as factor levels,
    so duplicated IDs stop the module ("factor level [2] is duplicated", U101),
    and a paper without an ``info`` row is left out of the summary while its
    sentences get an ``NA`` paper ID (U102). Here each paper contributes its
    ``info`` IDs, or its own ID when its ``info`` table is empty.
    """
    from metacheck.papers.tables import paper_id

    if isinstance(paper, Paper):
        papers: list[Any] = [paper]
    elif is_paper_list(paper):
        papers = list(paper.values()) if isinstance(paper, Mapping) else list(paper)
    else:
        return paper_id(paper)  # a table: "paper must be a paper or paperlist object."
    # the sentences carry the resolved IDs (U208), so the summary rows must too; the
    # search that built them has already warned
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PytacheckWarning)
        papers = list(resolve(papers))
    ids: list[str] = []
    for p in papers:
        own = paper_id(p)
        if not own and isinstance(p, Paper) and isinstance(p.paper_id, str):
            own = [p.paper_id]
        ids.extend(own)
    return list(dict.fromkeys(ids))


def _arrange(table: pd.DataFrame, paper_ids: Sequence[str]) -> pd.DataFrame:
    """``paper_id`` as ``factor(paper_id, paper_ids)``, ``arrange(paper_id, text_id)``, then
    ``as.character(paper_id)`` (ids that are not levels become ``NA``)."""
    n = len(table)
    level = {pid: i for i, pid in enumerate(paper_ids)}
    pids = table["paper_id"].tolist() if "paper_id" in table.columns else [None] * n
    codes = [level.get(p) if isinstance(p, str) else None for p in pids]
    keys = pd.DataFrame(
        {
            "paper_id": pd.array(codes, dtype="Int64"),
            "text_id": pd.array(
                [None if pd.isna(t) else t for t in table["text_id"].tolist()], dtype="Float64"
            )
            if "text_id" in table.columns
            else pd.array([None] * n, dtype="Float64"),
        }
    )
    order = keys.sort_values(
        ["paper_id", "text_id"], kind="stable", na_position="last"
    ).index.to_numpy()
    out = table.iloc[order].reset_index(drop=True)
    labels = [None if codes[i] is None else paper_ids[codes[i]] for i in order]
    out["paper_id"] = pd.Series(labels, dtype="string")
    return out


def _info(paper: Any, ids: Sequence[str]) -> pd.DataFrame | None:
    """The title and the declared article type of each paper, under the ID the module uses.

    ``None`` for something that is not a paper or a paper list.
    """
    if isinstance(paper, Paper):
        papers: list[Any] = [paper]
    elif is_paper_list(paper):
        papers = list(paper.values()) if isinstance(paper, Mapping) else list(paper)
    else:
        return None
    from metacheck.papers.tables import paper_id

    with warnings.catch_warnings():
        warnings.simplefilter("ignore", PytacheckWarning)
        papers = list(resolve(papers))
    rows: dict[str, tuple[str | None, str | None]] = {}
    for p in papers:
        own = paper_id(p)
        if not own and isinstance(p, Paper) and isinstance(p.paper_id, str):
            own = [p.paper_id]
        if own and own[0] in ids:
            rows.setdefault(own[0], _title_and_type(p) if isinstance(p, Paper) else (None, None))
    return pd.DataFrame(
        {
            "paper_id": list(rows),
            "title": pd.Series([t for t, _ in rows.values()], dtype="string"),
            "article_type": pd.Series([a for _, a in rows.values()], dtype="string"),
        }
    )


def _title_and_type(paper: Paper) -> tuple[str | None, str | None]:
    info = paper.info
    declared = info["article_type"].tolist() if "article_type" in info else []
    return paper.title, as_str(declared[0]) if declared else None


@dataclass
class _Found:
    """What is known about one paper: a row of the summary table."""

    paper_id: str
    approved: bool
    #: the strongest kind of statement the paper has
    kind: str | None
    statements: list[str] | None
    #: where the statement is from: "text", "metadata", "both" or "llm"
    source: str | None
    data_source: str
    needs: bool | None
    signs: str
    #: the sentences the data source rests on
    evidence: list[str]
    #: the class of the rules, when a language model was asked about any paper
    by_rules: str | None = None
    answer: _ethics_llm.Answer | None = None
    #: whether the data source is that of the model and not of the rules
    changed: bool = False

    @property
    def uncertain(self) -> bool:
        return self.data_source == "uncertain"

    @property
    def missing(self) -> bool:
        """Whether the paper may need a statement and has none.

        A statement is expected for the authors' own data and for records obtained for the study; a
        paper whose data source is uncertain is flagged too, as we could not rule out that it needs
        one.
        """
        return (self.needs is True or self.uncertain) and not self.approved

    @property
    def flag(self) -> str | None:
        """The light of the paper.

        Red: the search rules and the model both say, each on their own, that the authors collected
        data from people, and neither found a statement. Nearly all of these reports are right; of
        the other reports about half are. A sentence of the paper can also be shown: one the search
        rules found, or the words of the model when they are in the paper.
        """
        if not self.missing:
            return None
        a = self.answer
        if (
            a is not None
            and a.answered
            and self.by_rules == "own"
            and a.studied == "people"
            and a.origin == "collected"
            and not a.quote_missing
            and (
                (self.evidence and not self.changed) or (a.data_quote and not a.data_quote_closest)
            )
        ):
            return "red"
        return "yellow"


def _declared(paper: Any) -> dict[str, str]:
    """The ethics statement each paper declares, by ID (``.ethics_declared()``).

    A paper read from a publisher's XML has it in ``info.ethics_statement``, one read by bibr in the
    sections of the type "ethics".
    """
    out: dict[str, str] = {}

    def table(name: str, columns: set[str]) -> pd.DataFrame | None:
        try:
            x = paper_table(paper, name)
        except (TypeError, ValueError, KeyError):
            return None
        return x if columns <= set(x.columns) else None

    info = table("info", {"paper_id", "ethics_statement"})
    if info is not None:
        for pid, text in zip(
            info["paper_id"].tolist(), info["ethics_statement"].tolist(), strict=True
        ):
            if as_str(text):
                out.setdefault(str(pid), str(text))
    in_sections: dict[str, str] = {}
    section = table("section", {"paper_id", "section_id", "section_type"})
    text_ = table("text", {"paper_id", "section_id", "text"})
    if section is not None and text_ is not None:
        ethics = {
            (str(pid), sid)
            for pid, sid, kind in zip(
                section["paper_id"].tolist(),
                section["section_id"].tolist(),
                section["section_type"].tolist(),
                strict=True,
            )
            if (as_str(kind) or "").lower() == "ethics" and str(pid) not in out
        }
        parts: dict[str, list[str]] = {}
        if ethics:
            for pid, sid, text in zip(
                text_["paper_id"].tolist(),
                text_["section_id"].tolist(),
                text_["text"].tolist(),
                strict=True,
            ):
                if (str(pid), sid) in ethics and (as_str(text) or "").strip():
                    parts.setdefault(str(pid), []).append(str(text).strip())
        in_sections = {pid: " ".join(p) for pid, p in parts.items()}
    # some publishers list any text here: "The authors have nothing to report.", or only that
    # consent was given
    out = {
        pid: text
        for pid, text in out.items()
        if _declared_kind(text) or not has("nothing to report|consent", text)
    }
    # a section on ethics can also be about the risks of a method ("could be misused by ..."); in
    # another language the kind of the statement is not known
    return out | {
        pid: text
        for pid, text in in_sections.items()
        if _declared_kind(text) or not has(COMMON_ENGLISH, text)
    }


def _declared_kind(text: str) -> str | None:
    return ethics_kind([text], ["Ethics statement"])[0]


def _skipped_types(paper: Any) -> dict[str, str]:
    """The papers bibr confidently classifies as a type without live data (D85), by ID."""
    papers = (
        [paper] if isinstance(paper, Paper) else list(paper) if isinstance(paper, PaperList) else []
    )
    out: dict[str, str] = {}
    for p in papers:
        kind = skipped_type(p, NO_LIVE_DATA)
        if kind is not None:
            out[str(p.paper_id)] = kind
    return out


def _find(
    paper: Any, doc: Doc, ids: Sequence[str], use_bibr: bool
) -> tuple[pd.DataFrame, pd.DataFrame, list[_Found]]:
    """The statements, the sentences that show where the data came from, and what is known then."""
    from metacheck.module import get_prev_outputs
    from metacheck.papers.tables import _paper_notice

    sentences = text_search(doc)
    if "text" not in sentences:
        sentences["text"] = pd.Series([""] * len(sentences), index=sentences.index, dtype="string")
    table = sentences.copy()
    texts = [as_str(t) or "" for t in table["text"].tolist()]
    headers = [as_str(h) or "" for h in table["header"].tolist()] if "header" in table else None
    table["ethics_kind"] = pd.Series(ethics_kind(texts, headers), dtype="string")
    table = table.loc[table["ethics_kind"].notna()].reset_index(drop=True)
    table["ethics"] = pd.Series([True] * len(table), dtype="boolean")
    table = _arrange(table, ids)

    # where the data came from: read from the text, and from the results of the modules that ran
    # before this one
    prev = {
        m: {k: get_prev_outputs(m, k) for k in ("table", "ownership")}
        for m in _BEFORE
        if get_prev_outputs(m, "traffic_light") is not None
    }
    # D85: a paper bibr classifies as a review, commentary, erratum, ... collects no data from
    # participants, whatever its sentences about participants say; publisher/related notices too
    forced: dict[str, str] = {}
    if use_bibr:
        forced = {i: str(v) for i, v in _paper_notice(paper).items() if v is not None}
        forced |= {i: type_name(v) for i, v in _skipped_types(paper).items()}
    ds = _data_source(
        sentences, ids, info=_info(paper, ids), prev=prev, paper=paper, forced_none=forced
    )
    source = ds["evidence"]
    # the sentences that show the authors' own data collection, under the name the run scripts of
    # the preprint repositories count (totals.py)
    source["live_data"] = (source["sign"] == "own").astype("boolean")

    def of(x: pd.DataFrame, pid: str, column: str) -> list[str]:
        """The values of a paper, each once: one found at several places is given once (U102)."""
        if x.empty:
            return []
        mine = x.loc[(x["paper_id"] == pid).fillna(False), column]
        return list(dict.fromkeys(map(str, mine)))

    declared = _declared(paper)
    found = []
    for row in ds["summary"].itertuples():
        pid = row.paper_id
        kinds = set(of(table, pid, "ethics_kind"))
        statements = of(table, pid, "text") or None
        kind = next((k for k in KINDS if k in kinds), None)
        where = "text" if statements else None
        # The statement the article declares wins over a search that found nothing: it is the
        # statement.
        if pid in declared:
            where = "both" if statements else "metadata"
            if not statements:
                statements = [declared[pid]]
                kind = _declared_kind(declared[pid])
        found.append(
            _Found(
                paper_id=pid,
                approved=statements is not None,
                kind=kind,
                statements=statements,
                source=where,
                data_source=row.data_source,
                needs=None if pd.isna(row.needs_ethics) else bool(row.needs_ethics),
                signs=row.signs,
                evidence=of(source, pid, "text"),
            )
        )
    return table, source, found


# the language model ----


@dataclass
class _Asked:
    """What came of asking a language model."""

    #: why it gave no answers, for some papers or for all
    note: str | None = None
    model: str = ""
    structured: bool = True
    #: whether any paper got an answer
    answered: bool = False


def _ask_llm(paper: Any, doc: Doc, found: list[_Found], seed: Any) -> _Asked:
    """Ask a model about the papers that would be flagged, and take its answers over.

    And about those in another language, which the rules do not judge.
    """
    from metacheck.llm import llm_max_calls

    ask = [f for f in found if f.missing or (f.data_source == "other_language" and not f.approved)]
    n = len(ask)
    if n == 0:
        return _Asked()
    if n > llm_max_calls():
        return _Asked(
            f"The papers were not checked by the LLM: this needs {n} calls, but the maximum number "
            f"of calls is set to {llm_max_calls()}. Set `llm_max_calls({n})` (or higher) to allow it."
        )
    info = _info(paper, [f.paper_id for f in ask])
    known = {} if info is None else dict(zip(info["paper_id"], info["title"], strict=True))
    titles = {f.paper_id: as_str(known.get(f.paper_id)) for f in ask}
    result = _ethics_llm.ask(_ethics_llm.questions(text_search(doc), titles), seed)
    answers = result[0] if result else {}
    n_failed = sum(not (f.paper_id in answers and answers[f.paper_id].answered) for f in ask)
    if result is None or n_failed == n:
        return _Asked(
            "The LLM check failed to run, so this result comes from the search rules alone."
        )
    asked = _Asked(model=result[1], structured=result[2], answered=True)
    if n_failed:
        asked.note = (
            f"The LLM gave no usable answer for {n_failed} paper{plural(n_failed)}; the result for "
            f"{plural(n_failed, 'it', 'them')} comes from the search rules alone."
        )
    for f in found:
        f.by_rules = f.data_source
        if f.paper_id in answers:
            _take_over(f, answers[f.paper_id])
    return asked


def _take_over(f: _Found, a: _ethics_llm.Answer) -> None:
    """Change what is known about a paper to what the model answered."""
    f.answer = a
    if not a.answered or a.data_source is None:
        return
    # the class of the rules stays when the model cannot tell where the data came from, and when the
    # paper says that people were paid or recruited on a platform: the model gives one answer, and
    # can choose an open dataset the paper also analyses
    paid = f.data_source == "own" and _PAID in f.signs
    kept = paid and a.data_source not in ("own", "existing_records")
    unknown = a.data_source == "existing_unclear" and f.needs is True
    if a.data_source != f.data_source and not kept and not unknown:
        f.changed = True
        f.data_source = a.data_source
        f.needs = a.data_source in _NEED
        f.signs = _LLM_SIGN
        f.evidence = [a.data_quote] if a.data_quote else []
    if a.ethics_kind is not None:
        f.approved = True
        f.kind = a.ethics_kind
        f.statements = [a.statement_quote]
        f.source = "llm"


# the results ----


def _summary_table(found: list[_Found], asked: _Asked) -> pd.DataFrame:
    def column(values: Iterable[Any], dtype: Any = "string") -> Any:
        return pd.Series(list(values), dtype=dtype)

    table = pd.DataFrame(
        {
            "paper_id": column(f.paper_id for f in found),
            "ethics_approved": column((f.approved for f in found), "boolean"),
            "ethics_kind": column(f.kind for f in found),
            "ethics_statements": column((f.statements for f in found), object),
            "data_source": column(f.data_source for f in found),
            "needs_ethics": column((f.needs for f in found), "boolean"),
            "data_source_signs": column(f.signs for f in found),
            "data_source_statements": column((f.evidence or None for f in found), object),
            "ethics_source": column(f.source for f in found),
        }
    )
    if asked.answered:
        answers = [f.answer for f in found]
        table["data_source_rules"] = column(f.by_rules for f in found)
        table["llm_studied"] = column(a and a.studied for a in answers)
        table["llm_origin"] = column(a and a.origin for a in answers)
        table["llm_statement"] = column(a and a.statement for a in answers)
    table["ethics_flag"] = column(f.flag for f in found)
    return table


def _light_and_summary(found: list[_Found], asked: _Asked) -> tuple[str, str]:
    """The traffic light and the summary text."""
    n = len(found)
    papers = f"{n} paper{plural(n)}"
    flags = [f.flag for f in found]
    n_red, n_yellow = flags.count("red"), flags.count("yellow")
    n_check = sum(f.needs is True or f.uncertain for f in found)
    n_unsure = sum(f.missing and f.uncertain for f in found)
    n_missing = n_red + n_yellow - n_unsure
    # without a model never red: too many reports of the search rules alone are wrong (#695, point 2)
    light = "red" if n_red else "yellow" if n_yellow else "green" if n_check else "na"
    text = []
    if asked.answered and n_red + n_yellow:
        if n_red:
            text.append(
                f"{n_red} of {papers} reported data that the authors collected from people, and "
                "lacked an ethics statement."
            )
        if n_yellow:
            text.append(
                f"{n_yellow} of {papers} might need an ethics statement, and we found none."
            )
    elif n_red + n_yellow:
        if n_missing:
            text.append(
                f"{n_missing} of {papers} appeared to report data about people or animals that need "
                "an ethics statement, and lacked one."
            )
        if n_unsure:
            text.append(
                f"For {n_unsure} of {papers} we could not tell whether "
                f"{plural(n_unsure, 'it reports', 'they report')} data about people or animals, and "
                "found no ethics statement."
            )
    elif n_check:
        text.append(
            "All papers that appeared to report data about people or animals that need an ethics "
            "statement contained one."
        )
    elif n and all(f.data_source == "no_text" for f in found):
        text.append("We found no text to check for an ethics statement.")
    else:
        text.append(
            "No papers appeared to report data about people or animals that need an ethics "
            "statement."
        )
    n_language = sum(f.data_source == "other_language" for f in found)
    if n_language:
        not_read = (
            f"{n_language} of {papers} appeared not to be in English, and could not be checked."
        )
        text = [not_read] if n_language == n else [*text, not_read]
    if asked.note:
        text.append(asked.note)
    return light, " ".join(text)


def _quote(x: Sequence[str]) -> str:
    return "\n\n".join(f"> {t}" for t in x)


_MAIN = {
    ("own", True): "The paper appears to report data that the authors collected from people or "
    "animals, and it has an ethics statement.",
    ("own", False): "The paper appears to report data that the authors collected from people or "
    "animals, but we found no ethics statement. Such data need one: approval by an ethics committee, "
    "or a reason why none was needed. We based this on the sentences below. A paper can describe "
    "someone else's study in the same words; if these data are not the authors' own, no statement is "
    "needed.",
    ("existing_records", True): "The paper appears to analyse records about individual people that "
    "the authors obtained for this study, and it has an ethics statement.",
    (
        "existing_records",
        False,
    ): "The paper appears to analyse records about individual people that "
    "the authors obtained for this study, such as hospital records or a cohort, but we found no "
    "ethics statement. Such analyses usually need an approval or a waiver from an ethics committee.",
    ("existing_unclear", True): "The paper appears to analyse data about people, from a source we "
    "could not identify, and it has an ethics statement.",
    ("existing_unclear", False): "The paper appears to analyse data about people, but we could not "
    "tell where the data came from. If the authors collected them, or obtained records for this "
    "study, an ethics statement is needed. If they come from an open resource such as UK Biobank or "
    "NHANES, it is not. We found no ethics statement.",
    (
        "uncertain",
        True,
    ): "We could not tell whether this paper reports data about people or animals, "
    "but it has an ethics statement.",
    ("uncertain", False): "We could not tell whether this paper reports data about people or "
    "animals: the signs we look for were missing or pointed both ways. If it does, it needs an "
    "ethics statement, and we found none.",
}
_MAIN_EITHER = {
    "open_resource": "The paper appears to analyse an open resource, which needs no ethics statement "
    "of its own.",
    "animals_observed": "The paper appears to report data about animals that were only watched, "
    "counted or recorded, so we do not expect an ethics statement.",
    "other_language": "The article does not appear to be in English. This check looks for English "
    "words, so it cannot tell whether an ethics statement is needed.",
    "no_text": "The paper has too little text to check.",
}
_MAIN_RED = (
    "The paper reports data that the authors collected from people, but we found no ethics "
    "statement. Such data need one: approval by an ethics committee, or a reason why none was "
    "needed. The study may have been approved; if so, add the approval to the paper. This report can "
    "be wrong when the paper reviews or analyses the studies of others."
)


def _main(f: _Found) -> str:
    """What the data source of a paper means for the ethics statement."""
    if f.flag == "red" and f.data_source == "own":
        return _MAIN_RED
    if f.data_source == "none":
        basis = ""
        if not f.changed:
            signs = (
                f"we found: {f.signs}"
                if f.signs
                else "we found no method part, no sample description and no statistical results, and at "
                "most one sign that the authors collected data"
            )
            basis = f" ({signs})"
        return (
            f"The paper does not appear to report data about individual people or animals{basis}, so "
            "we do not expect an ethics statement."
        )
    return _MAIN_EITHER.get(f.data_source) or _MAIN[f.data_source, f.approved]


def _basis(f: _Found, evidence: list[str], said: str) -> str | None:
    """What the report rests on.

    *said* is the words of the model, when they are not in the paper word for word.
    """
    words = f'The language model based this on words such as "{said}".'
    if said and evidence:
        return (
            f"{words} These are not in the paper word for word. This is the sentence of the paper "
            f"closest to them:\n\n{_quote(evidence)}"
        )
    if said and f.answer:
        return (
            f"{words} We could not find these words, or a sentence like them, in the parts of the "
            f"paper that it read ({f.answer.sent}), so please check them."
        )
    if evidence:
        return f"We based this on:\n\n{_quote(evidence)}"
    if f.answer and f.data_source in (*_NEED, "uncertain"):
        return (
            "We cannot show a sentence of the paper for this: the language model did not point to "
            f"one. It read {f.answer.sent}."
        )
    if f.signs and f.data_source != "none" and f.signs != _LLM_SIGN:
        return f"We based this on: {f.signs}."
    return None


def _report(f: _Found, asked: _Asked) -> str:
    """The report of a single paper.

    What its data source says, the sentences it rests on, and the statement found.
    """
    evidence, said = f.evidence, ""
    a = f.answer
    if a is not None:
        # no sentence from the search rules: the words of the model, or the sentence closest to them
        from_model = f.changed or not evidence
        if from_model:
            evidence = [a.data_quote] if a.data_quote else []
            if a.data_quote_closest or not evidence:
                said = re.sub(r"\s+", " ", a.data_quote_model)[:300]
    main = _main(f)
    if not evidence or said:
        main = main.replace(" We based this on the sentences below.", "")
    parts = [main, _basis(f, evidence[:3], said)]
    if a is not None:
        parts.append(_llm_text(f, a, asked))
    parts.append(asked.note)
    if f.approved and f.kind == "rules" and f.needs:
        parts.append(
            "The statement says that the study followed ethical rules, but not that an ethics "
            "committee approved it or that no approval was needed."
        )
    if f.approved and f.kind == "not_needed" and f.data_source == "own":
        parts.append(
            "The statement says that no approval was needed, or that the study had no human "
            "participants or animals. Check that this is right for these data."
        )
    if not f.approved and f.needs and "consent" in f.signs:
        parts.append(
            "The paper mentions informed consent. That is not an approval by an ethics committee."
        )
    if f.approved:
        parts.append(f"Ethics statement:\n\n{_quote(f.statements or [])}")
    return "\n\n".join(p for p in parts if p)


def _llm_text(f: _Found, a: _ethics_llm.Answer, asked: _Asked) -> str:
    """What the language model added, for the report (``.ethics_llm_text()``)."""
    language = f.by_rules == "other_language"
    reason = (
        "because our search rules only work for articles in English"
        if language
        else "because our search rules found no ethics statement and could not rule out that one is "
        "needed"
    )
    text = [f"We asked the LLM model '{asked.model}' about this paper, {reason}."]
    if f.source == "llm":
        text.append("It found the statement below. Check that this statement is about this study.")
    elif a.answered and a.data_source not in _NEED and f.needs:
        text.append(
            "It judged that the data are not about people or animals, or come from an open resource. "
            "The paper also says that people were paid or recruited on a platform, so we still "
            "expect a statement about them."
        )
    elif not f.needs:
        text.append(
            "It judged that no statement is needed. A language model can be wrong; if the authors did "
            "collect data from people or animals, or obtained records about them, a statement is "
            "needed."
        )
    else:
        text.append(
            "It also judged that a statement is needed. It named one, but the words it quoted are "
            "not in the text it read, so we did not count it."
            if a.quote_missing
            else "It also judged that a statement is needed, and found none."
        )
        if language:
            text.append(
                "In our validation with the model gpt-oss:120b, 60% of such reports about articles in "
                "other languages were right (18 of 30), so please check this yourself."
            )
        elif f.flag == "red":
            text.append(
                "In our validation with the model gpt-oss:120b, 99% of such reports were right (690 of "
                "700)."
            )
    if not language and f.flag == "yellow":
        text.append(
            "This report is uncertain. In our validation with the model gpt-oss:120b, 47% of such "
            "reports were right (34 of 73), so please check yourself whether the study needed an "
            "ethics statement, and whether the paper has one."
        )
    if not asked.structured:
        text.append(
            "The provider does not support structured outputs for this schema, so prompt-based "
            "extraction was used instead."
        )
    return " ".join(text)


@module(
    title="Ethics Approval Check",
    description=(
        "This module searches for statements of ethics approval, IRB approval,\n"
        "institutional review board approval, and related terms."
    ),
    details="""
        The module looks in every sentence for a statement about ethics, and gives
        its kind (`ethics_kind`; the patterns are in `_ethics_statements.py`):
        - `approval`: an ethics committee approved or reviewed the study. The names
          of committees differ: institutional review board (IRB), research ethics
          committee, "Committee on Activities Involving Human Subjects", "Human
          Investigation Committee", animal care and use committee (IACUC), "Comité
          d'éthique", "Ethikkommission". Short abbreviations (REC, REB, DEC, IEC,
          IvD, CEEA) count only beside a word such as "approved" or "ethics", as
          they also stand for other things (IEC is a technical standard, a type of
          cell and a French grant);
        - `not_needed`: no approval was needed, the study was exempt, or the paper
          says that it had no human participants or animals;
        - `permit`: another authority approved the study (a ministry, a university,
          a data protection agency), or the authors had a permit or licence;
        - `rules`: the study followed ethical rules (the Declaration of Helsinki,
          the guidelines of the American Psychological Association) or the law on
          animal research, and the sentence names no approval.

        Under a heading about ethics, short sentences count too ("Not applicable.",
        "This study was approved by MIT.").

        Not counted: ethics as a topic, the editorial board of a journal, the
        Committee on Publication Ethics, approval of the manuscript by its authors
        or of a drug by an agency, and a template line the authors have not filled
        in ("[Add ethics approval ... here.]"). Informed consent alone is no
        statement either; the report says so when it is all the paper mentions.

        **When a statement is expected**

        The module sorts each paper by where its data came from (the internal
        `.data_source()`; the signs and how the rule was tested are described in
        `R/data-source.R`):
        - `own`: the authors collected data from people or animals, for this paper,
          in an earlier study of their own, or (a protocol) will collect them;
        - `existing_records`: records about individual people that the authors
          obtained for this study, such as hospital records or a cohort;
        - `existing_unclear`: existing data about people from a source the module
          could not identify;
        - `open_resource`: an open resource any researcher can use, such as UK
          Biobank or NHANES;
        - `none`: no data about people or animals (a review, simulation,
          commentary, theory, tutorial, coding of published papers, or figures
          about groups);
        - `uncertain`: the signs were missing or pointed both ways;
        - `other_language`: the article is not in English, and the module, which
          looks for English words, does not judge it;
        - `no_text`: the paper has no text.

        A statement is expected for `own`, `existing_records` and
        `existing_unclear`. A paper without a statement in these classes, or in
        `uncertain`, is flagged. The module reads the text, and the results of
        `power`, `stat_p_exact`, `stat_check`, `repo_check`, `data_check` and
        `prereg_check` when they ran before it (run it after them); without
        `stat_p_exact`, it finds the p-values in the text.

        On 2,013 journal articles in English, drawn at random from 34 collections
        and not used to make the rules, the module reported 535 as lacking a
        statement, and 472 of these (88%) did lack one (the earlier version: 463 of
        728, 64%). It reported 472 of the 498 articles (95%) that needed a statement
        and had none. Whether an article needed and had a statement was judged by
        language-model readers, not by people. The main errors: people's data in an
        open resource the module does not know, articles that describe other studies
        in the words of a new one, plants or insects that were "recruited", and tissue
        or animals mentioned only once.

        **With a language model**

        When a large language model is used (`llm_use(TRUE)`, or `llm = TRUE` for
        this module), it gets one question about each paper that would be flagged:
        who or what was studied, how the authors got the data, and whether there is
        a statement. It reads the title, the abstract, the method and other sentences
        that may matter. The paper stays flagged only when the model also says that
        it needs a statement and finds none. A statement the model finds counts only
        when the words it quotes are in the paper (`ethics_source` is then "llm").
        Papers that are not in English, which the rules do not judge, are judged by
        the model alone. Papers that the rules do not flag are not sent to the model.

        The columns `llm_studied`, `llm_origin` and `llm_statement` give its answers,
        and `data_source_rules` the class of the rules. `data_source` can then also be
        `animals_observed`: animals that were only watched or counted, for which no
        statement is expected. The model gives one answer about a paper that analyses
        an open dataset and also has participants of its own. When the rules find that
        people were paid, or recruited on a platform such as Prolific, the paper
        therefore stays flagged when the model says that the data are open or not
        about people. When more papers need a question than `llm_max_calls()`
        allows, or the model gives no usable answer, the result of the rules is used.

        The traffic light is red when the rules and the model both say, each on their
        own, that the authors collected data from people, and neither finds a
        statement. It is yellow for every other paper that may lack one: records about
        people, animals or tissue, articles in other languages, papers the rules were
        not sure about, papers for which the two disagree, and papers for which no
        sentence can be shown that the rules found or that the model quoted word for
        word. The report then shows the sentence closest to the words of the model,
        or names the parts of the paper that the model read. Without a model it is
        never red. The column `ethics_flag` gives the color of each paper. On the
        validation articles and on 454 articles of Collabra: Psychology, Open Mind and
        the Journal of Sports Sciences, 690 of 700 red reports (99%) were right, and 34
        of 73 yellow reports about articles in English (47%). On the three journals
        alone, which were not used to make the rules, this was 239 of 245 and 12 of 36.

        On the 2,013 articles in English, with the model gpt-oss:120b, 469 of 493
        reports (95%) were right, and 469 of the 498 missing statements (94%) were
        reported. The requirement that the quoted words are in the paper was added
        after this test. After repairs of mistakes in *Psychological Science* (#961),
        473 of 492 reports were right, and 473 of the 498 missing statements were
        reported; these articles had by then also been used to improve the rules. Of 87 articles in other languages, the model reported 30, 18
        of them rightly, and 18 of the 22 missing statements. Other models have not
        been validated. See scienceverse/validation, folder ethics_check.
    """,
    keywords=["general"],
    params={
        "paper": "a paper object or paperlist object",
        "use_bibr": 'whether a paper that bibr confidently classifies as a type without live data (`info$paper_type` is `review`, `meta_analysis`, `commentary`, `corrigendum`, `erratum` or `retraction`) is treated as `data_source = "none"`',
        "seed": "a seed for the LLM",
        "llm": "whether this check may use the language model (TRUE or FALSE); the default copies the global setting `llm_use()`",
    },
)
def ethics_check(
    paper: Any, use_bibr: bool = True, seed: Any = 8675309, llm: bool | None = None
) -> dict[str, Any]:
    """Port of ``inst/modules/ethics_check.R::ethics_check()``.

    Returns the sentences that are an ethics statement (``table``, flagged ``ethics``, and the
    sentences behind the data source, flagged ``live_data`` when they show the authors' own data
    collection), a per-paper summary (``summary_table``), the traffic light (``na``: no paper needs
    a statement; ``green``: every paper that does has one; ``yellow``: some may lack one; ``red``:
    the rules and a language model agree that one is missing), a summary text and, for a single
    paper, the report.

    Like R, *paper* may also be a plain list of papers. Papers with duplicated IDs are renamed
    (``ID~2``, U208) and summarised one by one, a paper without an ``info`` row is summarised under
    its own ID, and a text table without a ``text`` column has no sentences (metacheck stops or
    mislabels these, U101/U102). An empty paper list gives an empty result.
    """
    from metacheck.llm import llm_use
    from metacheck.module import _module_llm_set

    use_llm = llm_use() if llm is None else bool(_module_llm_set(llm))

    doc = _search_doc(paper)
    # a table fails here: "paper must be a paper or paperlist object."
    ids = _paper_ids(paper)
    table, source_table, found = _find(paper, doc, ids, use_bibr)
    asked = _ask_llm(paper, doc, found, seed) if use_llm else _Asked()

    light, summary_text = _light_and_summary(found, asked)
    skipped = _skipped_types(paper) if use_bibr else {}
    if len(ids) == 1 and ids[0] in skipped:
        summary_text = (
            f"bibr classifies the paper as {type_name(skipped[ids[0]])}, which collects no data from "
            "participants, so it needs no ethics approval statement."
        )
    # the sentences of the rules, for the papers of which the class is theirs
    changed = [f.paper_id for f in found if f.changed]
    source_table = source_table.loc[~source_table["paper_id"].isin(changed)]
    out = {
        "table": bind_rows([table, source_table]),
        "summary_table": _summary_table(found, asked),
        "na_replace": {"ethics_approved": False},
        "traffic_light": light,
        "summary_text": summary_text,
        "report": _report(found[0], asked) if len(found) == 1 else None,
    }
    # the full answers of the model, with its quotes and explanations
    if asked.answered:
        out["llm_answers"] = pd.DataFrame(
            [{"paper_id": f.paper_id, **f.answer._asdict()} for f in found if f.answer]
        )
    return out
