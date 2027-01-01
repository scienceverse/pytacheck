"""Sentence splitting: tokenizers::tokenize_sentences() (ICU sentence boundaries).

The expected sentences in fixtures/sentences.json were produced by R
(tokenizers 0.3.0, stringi with ICU 78.3) for real Grobid paragraphs,
hand-written edge cases and random strings over one character of every
Unicode Sentence_Break class.
"""

from __future__ import annotations

import json

import pandas as pd
import pytest

from metacheck.io.grobid import _process_full_text, _tokenize_sentences
from tests.io.conftest import IO_FIXTURES

CASES = json.loads((IO_FIXTURES / "sentences.json").read_text(encoding="utf-8"))["cases"]


@pytest.mark.parametrize("case", CASES, ids=range(len(CASES)))
def test_tokenize_sentences_matches_icu(case: dict) -> None:
    assert _tokenize_sentences(case["x"]) == case["sentences"]


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", []),
        ("   ", [""]),
        (None, [None]),
        ("Hello.  World", ["Hello.", "World"]),
        ("e.g. The", ["e.g.", "The"]),  # SB11: ATerm Sp Upper breaks
        ("U.S.A. is", ["U.S.A. is"]),  # SB8: lowercase continuation
        ("p. 3 and", ["p. 3 and"]),  # SB8 looks past digits to the lowercase
        ("Fig. 1a. Test", ["Fig. 1a.", "Test"]),
        ("3.5 x. 4", ["3.5 x.", "4"]),  # no lowercase follows: SB8 does not apply
        ("Why?! No.", ["Why?!", "No."]),  # SB8a
        ('He said "Stop." Then', ['He said "Stop."', "Then"]),  # SB9/SB10 closers
    ],
)
def test_tokenize_sentences_rules(text, expected) -> None:
    assert _tokenize_sentences(text) == expected


def _split(paragraph: str) -> list[str]:
    """The sentences of one paragraph of a Grobid file."""
    rows = pd.DataFrame(
        {
            "p": [1],
            "div": [1],
            "section": [None],
            "header": ["demo"],
            "formatted": [f"<p>{paragraph}</p>"],
        }
    )
    return _process_full_text(rows)["text"].tolist()


@pytest.mark.parametrize(
    "sentence",
    [
        "The rate did not differ (10.0% vs. 8.2%, p = .310; Table 4).",
        "Planned contrasts compared Far vs. No competitor.",
        "Some species (e.g. Iberian magpie) were seen.",
        "The scores (i.e. No records of 1) were low.",
        "The effect was small (cf. Table 2 and Figure 3).",
        "The results are shown in Supplementary Fig. 2A.",
        "The predictors are in the supplement (Figs. S1 and S2).",
        "This was the case in the last study (Exp. 2).",
        "Quotes are on several pages (Smith, 1998, pp. 3-4).",
        "It was approved by the committee (protocol no. 1234-5).",
        "Models were fitted in lme4 (v. 1.1 and ver. 2.0).",
        "This replicates the study of Adam et al. (2017) in full.",
        "This was found before (Grossman et al. 2008).",
        "The groups had the same age (M = 4.25, s.d. = 1.46).",
        "The mean was low (M = 80.3%, s.d. 10.3%, s.e.m. \u00b1 2).",
        "The test was significant (F = 51.18, d.f. = 1,24).",
        "The error was small (s.e. < 0.2).",
        "The slope was positive (std. coef. = 0.33, p < .001).",
        "The electrode contained 80 wt. % of it.",
        "The antibody (cat. #555997) was used.",
    ],
)
def test_no_split_after_an_abbreviation(sentence: str) -> None:
    written = sentence.replace("<", "&lt;")
    assert _split(f"{written} The next one is short.") == [sentence, "The next one is short."]


def test_no_split_after_an_abbreviation_in_a_tag() -> None:
    assert _split(
        'Far <hi rend="italic">vs.</hi> Near and Smith <hi>et al</hi>. <hi>(2014)</hi> agree. We stop.'
    ) == ["Far vs. Near and Smith et al. (2014) agree.", "We stop."]
    # inside a reference
    assert _split('See <ref type="bibr">Smith et al. (2014) vs. Jones</ref> here. We stop.') == [
        "See Smith et al. (2014) vs. Jones here.",
        "We stop.",
    ]


@pytest.mark.parametrize(
    ("first", "second"),
    [
        # an abbreviation can end a sentence
        ("This follows the study of Pavan et al.", "Additionally, it was stiff."),
        ("The profiles are shown in S10 Fig.", "The protein was estimated."),
        ("The tree is shown in S1 Fig.", "S2 Fig shows the other."),
        ("Data are presented as mean \u00b1 s.e.m.", "Normality was assessed."),
        ("Error bars show the s.e.m.", "(B) Same as in A."),
        ("All 15 subjects said no.", "The average was low."),
        ("It was sonicated for 20 sec.", "1% Triton was added."),
        ("It was not significant, n.s.", "This was expected."),
        ("They used a mobile app.", "12.5% of them stopped."),
        # the axis of a chart
        ("These were the least and the greatest.", "% 0 20 40"),
        # a single capital that is no initial
        ("We used the lme4 package in R.", "The model was linear."),
        ("The rats got vitamin D.", "This was mixed in food."),
        ("It is common in the U.S.", "We asked adults."),
        ("Values are in Appendix B.", "For each site we took one."),
    ],
)
def test_split_after_an_abbreviation_that_ends_a_sentence(first: str, second: str) -> None:
    assert _split(f"{first} {second}") == [first, second]
    assert _split(f"{first} {second.replace('food', '<b>food</b>')}") == [first, second]


@pytest.mark.parametrize(
    "sentence",
    [
        "This is A vs.",
        "This is by J. Smith and R. A. Fisher.",
        "It grows with S. Typhimurium.",
        "B. The panel shows the mean.",
    ],
)
def test_no_split_after_an_initial(sentence: str) -> None:
    assert _split(sentence) == [sentence]
