"""The ethics_check module with a language model (test-module-ethics_check.R, "With an LLM")."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.llm import _backend
from metacheck.modules import _ethics_llm
from metacheck.utils import local_options
from tests.mod_ethics.parity_support import ds_paper

OWN = "Participants were recruited online and gave informed consent."
SPANISH = [
    "Se realizaron entrevistas semiestructuradas con doce profesores de la universidad.",
    "Los participantes completaron un cuestionario sobre su experiencia docente.",
]


class Model:
    """Stands in for the model: gives one answer to every question, and keeps the questions."""

    def __init__(self) -> None:
        self.answer: dict[str, str] | None = {}
        self.seen: list[str] = []

    def complete(
        self, model: str, system: str, user: str, type: Any = None, *a: Any, **k: Any
    ) -> Any:
        self.seen.append(user)
        if self.answer is None or type is None:
            raise RuntimeError("HTTP 400 Bad Request")
        return {
            "data_quote": "",
            "studied": "people",
            "origin": "collected",
            "statement_quote": "",
            "statement": "none",
            "explanation": "Because.",
        } | self.answer


@pytest.fixture
def model(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Model]:
    fake = Model()
    monkeypatch.setenv("METACHECK_LLM_CACHE_DIR", str(tmp_path / "llmcache"))
    monkeypatch.setenv("GROQ_API_KEY", "test")
    monkeypatch.setattr(_backend, "complete", fake.complete)
    with local_options(
        {
            "metacheck.llm.use": True,
            "metacheck.llm.model": "groq/openai/gpt-oss-120b",
            "metacheck.llm.cache": False,
            "metacheck.llm_max_calls": 30,
        }
    ):
        yield fake


@pytest.fixture
def ask(model: Model) -> Callable[..., Any]:
    def run(paper: Any, answer: dict[str, str] | None = None) -> Any:
        model.answer = answer or {}
        return pc.module_run(paper, "ethics_check")

    return run


def own_paper(*extra: str, **k: Any) -> Any:
    return ds_paper(body=[OWN, *extra], header="Participants", **k)


def spanish_paper() -> Any:
    return ds_paper(
        body=SPANISH * 6, header="Método", title="Impacto de la docencia en doce profesores"
    )


def test_asked_only_about_papers_that_would_be_flagged(model: Model) -> None:
    approved = own_paper("This study was approved by the institutional review board.")
    mo = pc.module_run(approved, "ethics_check")
    assert mo.traffic_light == "green"
    theory = pc.test_paper("This paper presents a theoretical model of decision-making.")
    assert pc.module_run(theory, "ethics_check").traffic_light == "na"
    assert model.seen == []
    assert "llm_statement" not in mo.summary_table

    mo = pc.module_run(own_paper(abstract=["We studied choices."]), "ethics_check")
    assert len(model.seen) == 1
    assert model.seen[0].startswith(
        "TITLE: Test Paper\n\nABSTRACT: We studied choices.\n\nMETHOD AND NOTES: Participants were"
    )
    # the model agrees: red
    assert mo.traffic_light == "red"
    row = mo.summary_table.iloc[0]
    assert (row["ethics_flag"], row["data_source"], row["llm_statement"]) == ("red", "own", "none")
    assert "1 of 1 paper reported data that the authors collected from people" in mo.summary_text
    assert "of such reports were right (" in mo.report
    assert mo.llm_answers["explanation"].tolist() == ["Because."]

    # llm = FALSE keeps the module from asking
    mo = pc.module_run(own_paper(), "ethics_check", llm=False)
    assert len(model.seen) == 1
    assert "LLM" not in mo.report


@pytest.mark.parametrize(
    ("source", "answer"),
    [
        ("none", {"studied": "other", "origin": "not_applicable"}),
        ("open_resource", {"origin": "open"}),
        ("animals_observed", {"studied": "vertebrates", "origin": "observed"}),
    ],
)
def test_a_paper_that_needs_no_statement(
    ask: Callable[..., Any], source: str, answer: dict[str, str]
) -> None:
    mo = ask(own_paper(), answer)
    row = mo.summary_table.iloc[0]
    assert (row["data_source"], row["data_source_rules"]) == (source, "own")
    assert not row["needs_ethics"]
    assert mo.traffic_light == "na"
    assert "It judged that no statement is needed" in mo.report
    # the sentences behind the class of the rules are not shown as evidence
    assert OWN not in mo.report


def test_the_rules_decide_when_the_model_cannot_tell(ask: Callable[..., Any]) -> None:
    mo = ask(own_paper(), {"origin": "unclear"})
    assert mo.summary_table["data_source"].tolist() == ["own"]
    assert mo.traffic_light == "yellow"


def test_a_statement_counts_only_when_its_words_are_in_the_paper(ask: Callable[..., Any]) -> None:
    paper = own_paper("All steps were vetted by the Riverside panel.")
    assert pc.module_run(paper, "ethics_check", llm=False).traffic_light == "yellow"

    # capitals, spaces and punctuation may differ
    quote = "all steps were vetted  by the Riverside panel"
    mo = ask(paper, {"statement": "approval", "statement_quote": quote})
    assert mo.traffic_light == "green"
    row = mo.summary_table.iloc[0]
    assert (row["ethics_source"], row["ethics_kind"]) == ("llm", "approval")
    assert row["ethics_approved"]
    assert "> all steps were vetted" in mo.report

    made_up = "The ethics committee approved the study."
    mo = ask(paper, {"statement": "approval", "statement_quote": made_up})
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["ethics_approved"].tolist() == [False]
    assert "are not in the text it read" in mo.report
    assert "The ethics committee approved" not in mo.report

    # consent alone is no statement
    mo = ask(paper, {"statement": "consent", "statement_quote": "gave informed consent"})
    assert mo.traffic_light == "red"
    assert "mentions informed consent" in mo.report


def test_an_article_in_another_language_is_judged(ask: Callable[..., Any]) -> None:
    mo = ask(spanish_paper(), {"data_quote": "entrevistas semiestructuradas con doce profesores"})
    assert mo.summary_table["data_source"].tolist() == ["own"]
    assert mo.traffic_light == "yellow"
    assert "not to be in English" not in mo.summary_text
    assert "> entrevistas semiestructuradas" in mo.report
    assert (
        "60% of such reports about articles in other languages were right (18 of 30)" in mo.report
    )


def test_too_many_calls(model: Model) -> None:
    papers = pc.PaperList([own_paper(id="p1"), own_paper("They were paid.", id="p2")])
    with local_options({"metacheck.llm_max_calls": 1}):
        mo = pc.module_run(papers, "ethics_check")
    assert mo.traffic_light == "yellow"
    assert "llm_max_calls(2)" in mo.summary_text
    assert getattr(mo, "llm_answers", None) is None
    assert model.seen == []
    mo = pc.module_run(papers, "ethics_check")
    assert mo.summary_table["llm_statement"].tolist() == ["none", "none"]


@pytest.mark.filterwarnings("ignore")
@pytest.mark.parametrize("answer", [None, {"studied": "robots"}])
def test_failed_calls_and_unusable_answers(model: Model, answer: dict[str, str] | None) -> None:
    model.answer = answer
    mo = pc.module_run(own_paper(), "ethics_check")
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["data_source"].tolist() == ["own"]
    assert "failed to run" in mo.summary_text
    assert "failed to run" in mo.report


def _input(text: list[str], header: list[str]) -> str:
    sentences = pd.DataFrame({"text": text, "header": header, "section_type": [""] * len(text)})
    return _ethics_llm._input("T", sentences)[0]


def test_the_rest_of_a_short_article_fills_the_space_of_the_method() -> None:
    interests = "Declaration of Conflicting Interests"
    x = _input(
        [
            "Memory matters.",
            "We tested 20 observers.",
            "The authors declare no conflict of interest.",
        ],
        ["Introduction", "Results", interests],
    )
    assert (
        "METHOD AND NOTES: The authors declare no conflict of interest.\n\nREST OF THE ARTICLE" in x
    )
    assert "Memory matters. We tested 20 observers." in x
    # sentences about who was studied come first when there is no room for all
    long = " ".join(["word"] * 700)
    x = _input(
        [*[f"Theory {long}"] * 3, "We tested 20 observers.", "None."],
        ["Introduction"] * 3 + ["Results", interests],
    )
    assert "We tested 20 observers." in x
    # enough text on the method: nothing is added
    x = _input(["Memory matters.", long], ["Introduction", "Method"])
    assert "REST OF THE ARTICLE" not in x
    assert "Memory matters." not in x


def test_paid_participants_beside_an_open_dataset(ask: Callable[..., Any]) -> None:
    final = "All authors approved the final version of the manuscript."
    paper = ds_paper(
        body=[
            "Participants were recruited online and were paid $2.",
            "We also analyzed the World Values Survey.",
            final,
        ],
        header="Participants",
    )
    mo = ask(paper, {"origin": "open"})
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["data_source"].tolist() == ["own"]
    assert mo.summary_table["llm_origin"].tolist() == ["open"]
    assert "so we still expect a statement about them" in mo.report
    assert "It also judged that a statement is needed" not in mo.report

    # the approval of the manuscript is no ethics statement
    mo = ask(paper, {"statement": "approval", "statement_quote": final})
    assert mo.traffic_light == "red"
    assert mo.summary_table["ethics_approved"].tolist() == [False]
    assert "and found none" in mo.report


@pytest.mark.parametrize(
    "answer",
    [
        {"origin": "records"},
        {"studied": "vertebrates"},
        {"studied": "human_samples"},
        {"origin": "unclear"},
    ],
)
def test_records_animals_and_samples_are_to_check(
    ask: Callable[..., Any], answer: dict[str, str]
) -> None:
    mo = ask(own_paper(), answer)
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["ethics_flag"].tolist() == ["yellow"]
    assert "1 of 1 paper might need an ethics statement" in mo.summary_text
    assert "This report is uncertain" in mo.report


def test_a_red_paper_in_a_list(ask: Callable[..., Any]) -> None:
    other = ds_paper(body=["Memory is a topic of debate."], header="Introduction", id="p2")
    mo = ask(pc.PaperList([own_paper(), other]))
    assert mo.traffic_light == "red"
    assert mo.summary_table["ethics_flag"].fillna("").tolist() == ["red", ""]


def test_a_sentence_of_the_paper_is_shown_or_the_parts_that_were_read(
    ask: Callable[..., Any],
) -> None:
    # words that are not in the paper word for word (here translated): the closest sentence
    said = "entrevistas semiestructuradas with twelve profesores of the universidad"
    mo = ask(spanish_paper(), {"data_quote": said})
    assert mo.llm_answers["data_quote_closest"].tolist() == [True]
    assert (
        f'based this on words such as "{said}". These are not in the paper word for word. This is '
        "the sentence of the paper closest to them:\n\n> Se realizaron entrevistas"
    ) in mo.report
    assert "the sentences below" not in mo.report

    # words that are like no sentence of the paper: the words themselves
    said = "the authors interviewed twelve teachers"
    mo = ask(spanish_paper(), {"data_quote": said})
    answer = mo.llm_answers.iloc[0]
    assert (answer["data_quote"], answer["data_quote_model"]) == ("", said)
    assert (
        f'based this on words such as "{said}". We could not find these words, or a sentence like '
        "them, in the parts of the paper that it read (the title and the method part with its "
        "notes), so please check them."
    ) in mo.report

    # no words: the parts that the model read
    mo = ask(spanish_paper())
    assert (
        "We cannot show a sentence of the paper for this: the language model did not point to one. "
        "It read the title and the method part with its notes."
    ) in mo.report
    assert "the sentences below" not in mo.report
    assert "the answer of a language model" not in mo.report


def test_closest_sentence() -> None:
    start = "TITLE: a\n\nABSTRACT: \n\nMETHOD AND NOTES: "
    assert _ethics_llm._closest("too few", f"{start}Some sentence of the method part.") == ""
    text = (
        f"{start}We thank the lab. Children were tested at home by their parents.\n\n"
        "OTHER SENTENCES: Nothing | Else here to see"
    )
    assert (
        _ethics_llm._closest("children were tested online by their parents", text)
        == "Children were tested at home by their parents."
    )
