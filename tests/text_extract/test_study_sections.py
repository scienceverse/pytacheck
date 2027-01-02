"""Port of tests/testthat/test-study-sections.R (the study each part of a paper is about)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck import study_paragraphs, study_sections
from metacheck.text.study_sections import _header_code, study_label


def make(
    headers: Sequence[str], types: Sequence[str] | None = None, text: Sequence[str] | None = None
) -> pc.Paper:
    paper = pc.demopaper()
    n = range(1, len(headers) + 1)
    paper.section = pd.DataFrame(
        {
            "section_id": list(n),
            "header": list(headers),
            "level": 1,
            "parent_section_id": pd.array([pd.NA] * len(headers), dtype="Int64"),
            "section_type": list(types or ["method"] * len(headers)),
        }
    )
    text = text or ["Some text."] * len(headers)
    paper.text = pd.DataFrame(
        {"text": list(text), "text_id": list(n), "paragraph_id": list(n), "section_id": list(n)}
    )
    return paper


def column(table: pd.DataFrame, name: str) -> list[Any]:
    return [None if pd.isna(v) else v for v in table[name]]


def studies(headers: Sequence[str], *args: Any, **kwargs: Any) -> list[str | None]:
    return column(study_sections(make(headers, *args, **kwargs)), "study")


def test_a_header_starts_a_study_and_a_general_discussion_ends_it() -> None:
    assert len(study_sections(None)) == 0
    s = study_sections(
        make(
            [
                "Introduction",
                "Study 1",
                "Method",
                "Results",
                "Discussion",
                "Theory for the second study",
                "Study 2: A replication",
                "Method (Study 2)",
                "Discussion",
                "General Discussion",
                "References",
            ]
        )
    )
    assert column(s, "study") == [None, *["ex1"] * 4, None, *["ex2"] * 3, None, None]
    assert column(s, "how") == [
        "before",
        "header",
        "inherit",
        "inherit",
        "inherit",
        "between",
        "header",
        "header",
        "inherit",
        "general",
        "general",
    ]


@pytest.mark.parametrize(
    ("header", "codes"),
    [
        ("2.1 Experiment 2a: Replication", ["ex2a"]),
        ("2 Study one", ["ex1"]),
        ("Experiment II", ["ex2"]),
        ("Experiment #3", ["ex3"]),
        ("Results of Experiment 3", ["ex3"]),
        ("Novel tank test (Experiment 1)", ["ex1"]),
        ("Experiments 1a and 1b", ["ex1a", "ex1b"]),
        ("Simulation Study 1: path model", ["sim1"]),
        ("Pilot study", ["pilot"]),
        # headers that name no study of the paper
        ("Differences from Experiment 1", []),
        ("Comparison of Study 1 and Study 2", []),
        ("Overview of Studies 1-3", []),
        ("Experiments 1 and 2 Compared.", []),
        ("Experiment 2 of Kosch et al. (2022)", []),
        ("Study design and participants", []),
        ("The current study", []),
    ],
)
def test_the_studies_a_header_names(header: str, codes: list[str]) -> None:
    assert list(_header_code(header).codes) == codes


def test_the_first_study_without_a_header_of_its_own() -> None:
    s = study_sections(
        make(
            ["Introduction", "Method", "Results", "Experiment 2", "Method", "General Discussion"],
            ["intro", "method", "results", "method", "method", "discussion"],
        )
    )
    assert column(s, "study") == [None, "ex1", "ex1", "ex2", "ex2", None]
    assert column(s, "how")[1] == "implied"


def test_parts_of_a_study_and_papers_ordered_by_part() -> None:
    assert studies(["Study 1", "Pretest", "Main study", "Study 2"]) == ["ex1", "ex1", "ex1", "ex2"]
    headers = ["Method", "Study 1", "Study 2", "Results", "Study 1", "Study 2", "Discussion"]
    assert studies(headers) == [None, "ex1", "ex2", None, "ex1", "ex2", None]


def test_paragraphs_that_open_with_the_name_of_a_study() -> None:
    assert studies(
        ["Introduction", "Method", "Results", "Method", "Results"],
        text=[
            "We report Experiment 1 and Experiment 2.",
            "Experiment 1. Forty people took part.",
            "People were faster.",
            "Experiment 2. Sixty people took part.",
            "People were slower.",
        ],
    ) == [None, "ex1", "ex1", "ex2", "ex2"]


def test_a_section_whose_text_opens_with_the_next_study_starts_it() -> None:
    s = study_sections(
        make(
            [
                "Introduction",
                "Study 1",
                "Method",
                "Results",
                "Method",
                "Results",
                "General Discussion",
            ],
            text=[
                "We report two studies.",
                "Overview.",
                "Forty people took part.",
                "People were faster.",
                "In Study 2, sixty people took part.",
                "People were slower.",
                "Both studies.",
            ],
        )
    )
    assert column(s, "study") == [None, "ex1", "ex1", "ex1", "ex2", "ex2", None]
    assert column(s, "how")[4:6] == ["text", "text"]
    # not when the sentence names two studies, nor when a later header starts that study
    assert studies(
        ["Introduction", "Study 1", "Method", "Results", "Discussion", "Study 2", "Method"],
        text=[
            "We report two studies.",
            "Overview.",
            "Forty people took part.",
            "In Study 1 and 2 people were faster.",
            "In Study 2, we test this again.",
            "Overview.",
            "Sixty people took part.",
        ],
    ) == [None, "ex1", "ex1", "ex1", "ex1", "ex2", "ex2"]


def test_a_paper_with_one_study() -> None:
    s = study_sections(make(["Introduction", "Method", "Results"]))
    assert column(s, "study") == [None] * 3
    assert column(s, "how") == ["none"] * 3


def test_study_paragraphs() -> None:
    paper = pc.demopaper()
    paper.section = pd.DataFrame(
        {
            "section_id": [1, 2, 3, 4],
            "header": ["Method", "Study 1", "Study 2", "General Discussion"],
            "level": 1,
            "parent_section_id": pd.array([pd.NA] * 4, dtype="Int64"),
            "section_type": "method",
        }
    )
    paper.text = pd.DataFrame(
        {
            "text": [
                "We report Study 1 and Study 2.",
                "For Study 2, a power analysis gave 80 participants.",
                "Forty people took part.",
                "Sixty people took part.",
                "Study 1 and Study 2 agree.",
            ],
            "text_id": [1, 2, 3, 4, 5],
            "paragraph_id": [1, 2, 1, 1, 1],
            "section_id": [1, 1, 2, 3, 4],
        }
    )
    s = study_paragraphs(paper)
    assert column(s, "study") == [None, "ex2", "ex1", "ex2", None]
    assert column(s, "how")[1] == "mention"
    assert len(study_paragraphs(None)) == 0


@pytest.mark.parametrize(
    ("code", "label"),
    [
        ("ex1", "Study 1"),
        ("ex2a", "Study 2a"),
        ("ex1a+ex1b", "Studies 1a and 1b"),
        ("ex1+ex2+ex3", "Studies 1, 2 and 3"),
        ("pilot1", "Pilot 1"),
        ("pilot", "Pilot"),
        ("sim2", "Simulation 2"),
        ("main", "Main study"),
        ("followup", "Follow-up"),
        ("pilot+ex1", "Pilot and Study 1"),
    ],
)
def test_codes_are_written_in_words_for_a_report(code: str, label: str) -> None:
    assert study_label(code) == label
