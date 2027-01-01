"""Tests of the funding_check and funding_check_oi modules.

Ports ``test_that("funding_check", ...)`` of metacheck's
``tests/testthat/test-module-declarations.R`` (and the same checks for the
over-inclusive variant, which upstream does not test), plus unit tests of the
rtransparent helpers in :mod:`metacheck.modules._funding`.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

import metacheck as pc
from metacheck.modules import _funding as F


def run(paper, module: str, **kwargs):  # type: ignore[no-untyped-def]
    """``module_run()``; "funding_check_oi" is funding_check(overinclusive = TRUE), which replaced the
    funding_check_oi module in metacheck 0.5."""
    if module == "funding_check_oi":
        return pc.module_run(paper, "funding_check", overinclusive=True, **kwargs)
    return pc.module_run(paper, module, **kwargs)


FOUND = "This research was funded by UKRI grant #202020."
NONE = "The funding for arts is not great."


def test_author_named_grant_is_not_a_funding_heading() -> None:
    credit = "Grant Taylor: methodology, funding acquisition."
    funded = "Grant Taylor was supported by the Science Foundation, grant 4155."
    p = pc.test_paper([credit, funded])
    p.section["section_type"] = "author_contributions"
    p.author = pd.DataFrame({"author_id": [1], "given": ["Grant"], "family": ["Taylor"]})
    assert run(p, "funding_check").table["text"].tolist() == [funded]
    assert p.text["text"].tolist() == [credit, funded]


# ---------------------------------------------------------------------------
# test-module-declarations.R: test_that("funding_check", ...)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("module", ["funding_check", "funding_check_oi"])
def test_module_declarations(module: str, demo: pc.Paper) -> None:
    mods = pc.module_list()["name"].tolist()
    assert "funding_check" in mods
    # metacheck 0.5 removed funding_check_oi: it is funding_check(overinclusive = TRUE)
    assert "funding_check_oi" not in mods

    run(demo, module)

    # no funding
    mo = run(pc.test_paper([NONE]), module)
    assert mo.traffic_light == "red"
    assert len(mo.table) == 0

    # has funding
    mo = run(pc.test_paper([FOUND]), module)
    assert mo.traffic_light == "green"
    assert len(mo.table) == 1

    # paperlist
    paper = pc.PaperList([pc.test_paper([FOUND]), pc.test_paper([NONE])])
    mo = run(paper, module)
    assert len(mo.summary_table) == 2
    assert mo.summary_table["funding_found"].tolist() == [True, False]


# ---------------------------------------------------------------------------
# module outputs
# ---------------------------------------------------------------------------


def test_module_metadata() -> None:
    info = pc.module_info("funding_check")
    assert info.name == "funding_check"
    assert info.keywords == ("general",)
    assert info.requires == ()
    assert info.description == "Identify and extract funding statements."
    assert info.title == "Funding Check"


@pytest.mark.parametrize("module", ["funding_check", "funding_check_oi"])
def test_outputs_green(module: str) -> None:
    mo = run(pc.test_paper([FOUND, "Other text."]), module)
    assert list(mo.table.columns) == ["paper_id", "text"]
    assert mo.table["text"].tolist() == [FOUND]
    assert mo.summary_text == "A funding statement was detected."
    assert mo.report[0] == "The following text about funding was detected:"
    assert mo.report[1].data.iloc[:, 0].tolist() == [FOUND]
    assert mo.extras["na_replace"] == {"funding_found": False}
    assert list(mo.summary_table.columns) == [
        "paper_id",
        "funding_found",
        "funding_source",
        "funder_n",
        "award_n",
        "notice",
    ]
    assert mo.summary_table["funding_source"].tolist() == ["text"]
    assert mo.funders.empty


@pytest.mark.parametrize("module", ["funding_check", "funding_check_oi"])
def test_outputs_red_and_empty(module: str) -> None:
    mo = run(pc.test_paper([NONE]), module)
    assert mo.traffic_light == "red"
    assert list(mo.table.columns) == ["paper_id", "text"]
    assert len(mo.table) == 0
    assert mo.summary_text == "No funding statement was detected."
    assert mo.report == "No funding statement was detected. Consider adding one."
    assert mo.summary_table["funding_found"].tolist() == [False]


@pytest.mark.parametrize("module", ["funding_check", "funding_check_oi"])
def test_empty_paper_has_nothing_to_check(module: str) -> None:
    # metacheck 0.4: a paper with no text and no references gets .empty_input_result()
    paper = pc.test_paper([])
    mo = run(paper, module)
    assert mo.traffic_light == "na"
    assert mo.summary_text == "There was no text to check."
    assert list(mo.summary_table.columns) == ["paper_id"]
    assert mo.summary_table["paper_id"].tolist() == [paper.paper_id]


def test_funding_check_psychsci(psychsci: pc.PaperList) -> None:
    mo = run(psychsci, "funding_check")
    assert mo.traffic_light == "green"
    assert mo.summary_table["funding_found"].tolist() == [True, True, True]
    assert mo.table["text"].iloc[1] == (
        "Funding G. L. Malcolm was supported by Economic and Social Research Council "
        "Grant PTA-026-27-2500."
    )


def test_funding_check_several_title_lines() -> None:
    # U103: metacheck's `if (!is.na(article[a + 1]))` stops for two "Funding" title
    # lines ("the condition has length > 1"); each title and its next line are kept
    paper = pc.test_paper(["Funding", "Funding:", "The study was supported by grant 123."])
    mo = run(paper, "funding_check")
    assert mo.table["text"].tolist() == ["Funding Funding: The study was supported by grant 123."]


def test_funding_check_out_of_range_index() -> None:
    # U103: "Funding" followed by an empty last line: metacheck pastes the line
    # after that, past the end, as "Funding NA"
    mo = run(pc.test_paper(["Funding", ""]), "funding_check")
    assert mo.table["text"].tolist() == ["Funding"]


@pytest.mark.parametrize(
    "sentence",
    [
        "We thank the Wellcome Foundation for funding this research.",
        "The Gates Foundation provided funding for this research.",
        "We received support from the Templeton Foundation.",
    ],
)
def test_funding_check_foundation(sentence: str) -> None:
    # U104: metacheck's "Ffoundation(|s)" never matches, so these were missed
    mo = run(pc.test_paper(["Introduction text.", sentence]), "funding_check")
    assert mo.table["text"].tolist() == [sentence]


def test_funding_check_acknowledgement_fallback() -> None:
    paper = pc.test_paper(
        [
            "We studied things.",
            "Acknowledgements",
            "Thanks to the lab; this was funded partly by a charity.",
            "Project number 5 is ours.",
            "References",
        ]
    )
    mo = run(paper, "funding_check")
    assert mo.table["text"].tolist() == [
        "Thanks to the lab; this was funded partly by a charity. Project number 5 is ours."
    ]


def test_funding_check_oi_prefers_funding_sections() -> None:
    from metacheck.modules.funding_check import _funding_overinclusive
    from tests.mod_funding.parity_support import sectioned

    sentences = [
        "This work was supported by grant 1.",
        "Our study was funded by the ERC.",
        "Unrelated support for the theory in this paper.",
    ]
    p = sectioned(sentences, ["intro", "funding", "discussion"])
    # of the sentences only the looser search finds, those in a favoured section win
    assert _funding_overinclusive(p)["text"].tolist() == ["Our study was funded by the ERC."]
    # overinclusive = True also includes everything the normal search finds (#719)
    mo = run(p, "funding_check_oi")
    assert set(mo.table["text"].tolist()) == {
        "Our study was funded by the ERC.",
        "This work was supported by grant 1.",
    }
    # U105: acknowledgment sections are favoured too (metacheck lists only
    # "acknowledgement", which is not its section type, and keeps all three)
    for ack in ("acknowledgment", "acknowledgement"):
        p_ack = sectioned(sentences, ["intro", ack, "discussion"])
        assert _funding_overinclusive(p_ack)["text"].tolist() == [
            "Our study was funded by the ERC."
        ]
        mo = run(p_ack, "funding_check_oi")
        assert set(mo.table["text"].tolist()) == {
            "Our study was funded by the ERC.",
            "This work was supported by grant 1.",
        }


def test_modules_do_not_mutate(psychsci: pc.PaperList) -> None:
    before = [p.copy() for p in psychsci]
    for module in ("funding_check", "funding_check_oi"):
        run(psychsci, module)
    assert all(a == b for a, b in zip(before, psychsci, strict=True))


# ---------------------------------------------------------------------------
# rtransparent helpers
# ---------------------------------------------------------------------------


def test_rtransparent_funding_basic() -> None:
    text = ["Intro.", "This study was funded by the Wellcome Trust.", "End."]
    assert F.rtransparent_funding(text) == "This study was funded by the Wellcome Trust."
    assert F.rtransparent_funding([]) == ""
    assert F.rtransparent_funding(["Nothing to see."]) == ""
    # absence statements are removed ...
    assert F.rtransparent_funding(["No information about funding was received."]) == ""
    # ... but "no funding" is a funding disclosure
    assert F.rtransparent_funding(["No funding was received for this study."]) == (
        "No funding was received for this study."
    )


def test_locators_are_zero_based() -> None:
    article = ["Intro.", "Funding", "", "Money came from the ERC."]
    assert F.get_fund_2(article) == [1, 3]
    assert F.get_fund_2(["Intro.", "Funding"]) == [1]
    assert F.get_support_1(["x", "This study was funded by the ERC."]) == [1]
    assert F._where_refs_txt(["a", "References", "b", "References"]) == [3]
    assert F._where_refs_txt(["a"]) == []


def test_character_checks() -> None:
    with pytest.raises(TypeError, match=r"is\.character\(article\) is not TRUE"):
        F.get_support_1([1, 2])
    with pytest.raises(TypeError, match=r"is\.character\(article\) is not TRUE"):
        F.negate_absence_1(None)
    assert F.get_support_1("This study was funded by the ERC.") == [0]
    assert F.get_support_1(pd.Series(["x", "This study was funded by the ERC."])) == [1]


def test_bound_and_title_helpers() -> None:
    assert F._bound(["a", "b"]) == ["a\\b", "b\\b"]
    assert F._bound(["a"], "both") == ["\\b[[:alnum:]]{0,1}a\\b"]
    assert F._bound([], "end") == ["\\b"]
    with pytest.raises(ValueError, match=r"Unknown location in \.bound"):
        F._bound(["a"], "middle")
    assert F._encase(["a", "b"]) == "(a|b)"
    assert F._title("X") == "^X(|:|\\.)$"
    assert F._max_words("x") == "x(?:\\s+\\w+){0,3}"


def test_create_synonyms_is_a_copy() -> None:
    syn = F._create_synonyms()
    syn["financial"].append("for supporting")
    assert "for supporting" not in F._create_synonyms()["financial"]
    assert syn["txt"] == ["[a-zA-Z0-9\\s,()\\[\\]/:-]*"]


# ---------------------------------------------------------------------------
# the literal prefilter never drops a real match
# ---------------------------------------------------------------------------


def _all_patterns() -> list[str]:
    from tests.mod_funding.parity_support import _pattern_table

    pats: list[str] = []
    for fn in _pattern_table().values():
        pats.extend(fn())
    return list(dict.fromkeys(pats))


def test_prefilter_matches_full_scan(psychsci: pc.PaperList) -> None:
    from metacheck._r.regex import grepl
    from metacheck.text import text_search
    from tests.mod_funding.make_parity_cases import BATTERY, BATTERY_2

    texts = text_search(psychsci)["text"].tolist()
    texts += (
        BATTERY
        + BATTERY_2
        + [
            "J. R. R. Tolkien wrote it.",
            "Mr.\u00a0Smith and Mrs.\u2003Jones.\u00a7 sign.",
            "It's the authors' work, isn't it? the cats' toys",
            "There were no financial relationships with conflicts here.",
            "The authors declare no conflict and were not funded by anyone.",
            "Conflicts of interest and funding",
            "",
        ]
    )
    texts += [t.upper() for t in BATTERY] + [t.lower() for t in BATTERY]
    for pattern in _all_patterns():
        for ignore_case in (False, True):
            full = np.array(grepl(pattern, texts, ignore_case=ignore_case, perl=True))
            fast = F._Article(texts).mask(pattern, ignore_case)
            assert (full == fast).all(), pattern


def test_prefilter_matches_full_scan_for_tre_patterns() -> None:
    # the two patterns the module runs with TRE (perl = FALSE)
    from metacheck._r.regex import grepl

    texts: list[str | None] = [
        None,
        "",
        "1. Introduction",
        "1 Introduction",
        "12 Introduction",
        "Authors are required to disclose what they disclosed none",
        "required to disclose.\nSomething disclosed none",
        "REQUIRED TO DISCLOSE ... DISCLOSED NONE",
    ]
    for pattern in ("^1(|\\.)\\s+[A-Z]", "required to disclose.*disclosed none"):
        for ignore_case in (False, True):
            full = np.array(grepl(pattern, texts, ignore_case=ignore_case))
            fast = F._Article(texts).mask(pattern, ignore_case, perl=False)
            assert (full == fast).all(), pattern


@pytest.mark.parametrize("module", ["funding_check"])
def test_help_text_names_funding_statements(module: str) -> None:
    # U83: metacheck's help (copied from coi_check) says "the conflict of interest
    # statement was found"
    details = pc.module_info(module).details
    assert "the sentences in which the funding statement was found" in details
    assert "conflict of interest" not in details


# ---------------------------------------------------------------------------
# test-module-funding_check.R (metacheck 0.5)
# ---------------------------------------------------------------------------

UPSTREAM_FIXTURES = (
    __import__("pathlib").Path(__file__).parents[2] / "upstream/metacheck/tests/testthat/fixtures"
)


def _info_paper(text: object, **info: object) -> pc.Paper:
    from tests.mod_coi.parity_support import statement_paper

    return statement_paper(text, **info)


def test_overinclusive_has_the_steps_of_the_normal_search() -> None:
    p = pc.test_paper(["We thank the foundation for its support of the authors."])
    assert pc.module_run(p, "funding_check").traffic_light == "red"
    mo = pc.module_run(p, "funding_check", overinclusive=True)
    assert mo.traffic_light == "green"
    assert mo.summary_table["funding_source"].tolist() == ["text"]
    full = pc.read(UPSTREAM_FIXTURES / "bibr12" / "full.json")
    assert pc.module_run(full, "funding_check").traffic_light == "green"
    assert pc.module_run(full, "funding_check", overinclusive=True).traffic_light == "green"


def test_declared_funders() -> None:
    p = pc.read(UPSTREAM_FIXTURES / "formats" / "jats_cases.xml")
    mo = pc.module_run(p, "funding_check")
    assert mo.summary_table["funding_source"].tolist() == ["both"]
    assert mo.funders["funder"].tolist() == ["Test Foundation"]
    assert mo.summary_table["funder_n"].tolist() == [1]
    assert mo.summary_table["award_n"].tolist() == [1]
    # declared funders and no sentence about funding: still found
    p = pc.read(UPSTREAM_FIXTURES / "bibr12" / "full.json")
    mo = pc.module_run(p, "funding_check")
    assert mo.traffic_light == "green"
    assert mo.summary_table["funding_source"].tolist() == ["metadata"]
    # a paper read from a PDF has no funding table
    g = pc.read(pc.demofile("xml"))
    mo = pc.module_run(g, "funding_check")
    assert len(mo.funders) == 0
    assert mo.summary_table["funder_n"].tolist() == [0]


def test_notice_is_na_also_with_funding_text() -> None:
    text = [
        "In the original article, the funding statement was incomplete.",
        "The correct statement is: This research was funded by the Dutch Research Council "
        "(NWO), grant 452-17-013.",
    ]
    assert pc.module_run(pc.test_paper(text), "funding_check").traffic_light == "green"
    mo = pc.module_run(_info_paper(text, article_type="correction"), "funding_check")
    assert mo.traffic_light == "na"
    assert "this is a correction notice" in mo.summary_text.lower()
    assert mo.summary_table["funding_found"].tolist() == [True]
    assert "NWO" in mo.table["text"].iloc[0]


def test_notice_rule_per_paper() -> None:
    from tests.mod_coi.parity_support import statement_papers

    fund = "This research was funded by the Dutch Research Council (NWO), grant 452-17-013."
    corr = {"article_type": "correction"}
    mo = pc.module_run(
        statement_papers(
            [{"text": "Table 1 was wrong.", "paper_id": "n1", **corr},
             {"text": "Table 2 was wrong.", "paper_id": "n2", **corr}]
        ),
        "funding_check",
    )  # fmt: skip
    assert mo.traffic_light == "na"
    assert mo.summary_table["notice"].tolist() == ["a correction notice"] * 2
    mo = pc.module_run(
        statement_papers(
            [{"text": fund, "paper_id": "n1", **corr}, {"text": fund, "paper_id": "n2", **corr}]
        ),
        "funding_check",
    )
    assert mo.traffic_light == "na"
    mo = pc.module_run(
        statement_papers(
            [
                {"text": fund, "paper_id": "n1", **corr},
                {"text": "We ran a study.", "paper_id": "a1"},
            ]
        ),
        "funding_check",
    )
    assert mo.traffic_light == "red"
    assert mo.summary_text == "No funding statement was detected."
    assert any("Not counted: 1 paper is a notice" in str(b) for b in mo.report)
    mo = pc.module_run(
        statement_papers(
            [
                {"text": "Table 1 was wrong.", "paper_id": "n1", **corr},
                {"text": fund, "paper_id": "a1"},
            ]
        ),
        "funding_check",
    )
    assert mo.traffic_light == "green"


@pytest.mark.parametrize(
    ("sentence", "found"),
    [
        ("This research received no specific grant from any funding agency in the public, "
         "commercial, or not-for-profit sectors.", True),
        ("This research did not receive any specific grant from funding agencies in the public, "
         "commercial, or not-for-profit sectors.", True),
        ("This research received no external funding.", True),
        ("The authors did not receive support from any organization for the submitted work.", True),
        ("The authors did not receive any sponsorship to carry out the research reported in the "
         "present manuscript.", True),
        ("This study was not funded.", True),
        ("The study was conducted without external funding.", True),
        ("We have no funding to disclose.", True),
        ("Open access funding provided by Eindhoven University of Technology.", True),
        ("Participants did not receive any feedback on their performance.", False),
        ("The control group did not receive any training.", False),
        ("Children without any siblings were excluded.", False),
    ],
)  # fmt: skip
def test_standard_no_funding_statements(sentence: str, found: bool) -> None:
    note = pc.test_paper(
        ["Author note", "Correspondence concerning this article should be addressed to A. Author.",
         sentence]
    )  # fmt: skip
    assert (pc.module_run(note, "funding_check").traffic_light == "green") is found


# ---------------------------------------------------------------------------
# #819 / #719: section headings, CRediT roles, expanded wordings, declared statement
# ---------------------------------------------------------------------------


def _fund_section_paper(header: str, paragraphs: str | list[str]) -> pc.Paper:
    pars = [paragraphs] if isinstance(paragraphs, str) else list(paragraphs)
    p = pc.test_paper(["We ran a study.", *pars])
    text = p["text"].copy()
    text["section_id"] = pd.Series([1, *([2] * len(pars))], dtype="Int64")
    text["paragraph_id"] = pd.Series([1, *[i + 2 for i in range(len(pars))]], dtype="Int64")
    p["text"] = text
    p["section"] = pd.DataFrame(
        {
            "section_id": pd.Series([1, 2], dtype="Int64"),
            "header": pd.Series(["Method", header], dtype="string"),
            "parent_section_id": pd.Series([None, None], dtype="Int64"),
            "section_type": pd.Series(["unknown", "unknown"], dtype="string"),
            "classification_score": pd.Series([0.0, 0.0], dtype="float64"),
        }
    )
    return p


def test_section_heading_statement() -> None:
    def check(header: str, paragraphs: str | list[str], **kwargs: object) -> object:
        return pc.module_run(_fund_section_paper(header, paragraphs), "funding_check", **kwargs)

    # the words about funding are only in the heading (first paragraph only)
    mo = check("Funding", ["None.", "Publisher's note: maps."])
    assert mo.traffic_light == "green"
    assert mo.table["text"].tolist() == ["Funding None."]
    assert mo.summary_table["funding_source"].tolist() == ["text"]
    assert check("Funding", "None.", overinclusive=True).traffic_light == "green"
    assert check("Funding", "Ghent University 01P05517.").traffic_light == "green"
    # a heading whose letters PDF reading split
    assert check("F U N D I N G", "None.").traffic_light == "green"
    assert check("Financial support", "None.").traffic_light == "green"
    # combined heading: paragraph must name money or say nothing to state
    assert check("Conflict of Interest and Funding", "None.").traffic_light == "green"
    assert (
        check("Conflict of Interest and Funding", "Ghent University grant 01P05517.").traffic_light
        == "green"
    )
    assert (
        check(
            "Conflict of Interest and Funding", "The authors declare no conflict of interest."
        ).traffic_light
        == "red"
    )
    assert (
        check(
            "Acknowledgements and Funding", "We are grateful to Jo Smith for comments."
        ).traffic_light
        == "red"
    )
    # headings that are not funding statements
    assert check("Funding acquisition", "A. Author.").traffic_light == "red"
    assert check("How the funding of science changed", "It changed a lot.").traffic_light == "red"
    assert check("Conflict of Interest", "None.").traffic_light == "red"
    # a statement the sentence search finds is not given twice
    mo = check("Funding", "This research was supported by NIH grant 456.")
    assert len(mo.table) == 1
    # a statement elsewhere in the paper is kept next to the section's
    p = _fund_section_paper("Funding", "See the acknowledgements.")
    text = p["text"].copy()
    text.loc[0, "text"] = "This research was supported by NIH grant 456."
    p["text"] = text
    mo = pc.module_run(p, "funding_check")
    assert len(mo.table) == 2
    assert any("NIH grant 456" in t for t in mo.table["text"].tolist())


def test_credit_author_roles_are_not_funding_statement() -> None:
    credit = [
        "Author contributions",
        "A. Author: Conceptualization, Funding acquisition, Writing.",
        "B. Author: Funding Acquisition, Project administration, Supervision of the study.",
    ]
    assert pc.module_run(pc.test_paper(credit), "funding_check").traffic_light == "red"
    assert (
        pc.module_run(pc.test_paper(credit), "funding_check", overinclusive=True).traffic_light
        == "red"
    )
    # a statement next to the roles is still found, and only the statement
    mo = pc.module_run(
        pc.test_paper([*credit, "This research was supported by NIH grant 456."]),
        "funding_check",
    )
    assert mo.table["text"].tolist() == ["This research was supported by NIH grant 456."]


@pytest.mark.parametrize(
    ("sentence", "found"),
    [
        # no funding
        ("There is no funding.", True),
        ("There was no external funding for this project.", True),
        ("No funding was involved.", True),
        ("No specific funding was received for this study.", True),
        ("Authors state no funding involved.", True),
        ("The authors report no sources of funding.", True),
        ("This work was not supported by any specific funding.", True),
        ("The authors declare no conflict of interest and no funding.", True),
        ("The author has no funding to report.", True),
        ("We have not received any funding for this work.", True),
        # funding
        ("We thank the Templeton Foundation for funding.", True),
        ("The authors thank the university for financial support.", True),
        ("D.L. acknowledges financial support from the Dutch Research Council.", True),
        ("The Economic and Social Research Council supported this research.", True),
        ("This work was made possible by a grant from the John Templeton Foundation.", True),
        ("Funding was provided by USGS.", True),
        # not statements about the funding of the study
        ("There is little or no funding for replication studies.", False),
        ("We found no support for this hypothesis.", False),
        ("We thank our colleagues for their support.", False),
        ("Social support was provided by peers.", False),
        ("The data supported the hypothesis of this research.", False),
    ],
)
def test_more_wordings_of_no_funding_and_funding(sentence: str, found: bool) -> None:
    note = pc.test_paper(
        [
            "Author note",
            "Correspondence concerning this article should be addressed to A. Author.",
            sentence,
        ]
    )
    assert (pc.module_run(note, "funding_check").traffic_light == "green") is found


def test_funding_provided_by_in_overinclusive() -> None:
    note = pc.test_paper(
        [
            "Author note",
            "Correspondence concerning this article should be addressed to A. Author.",
            "Funding was provided by USGS.",
        ]
    )
    assert pc.module_run(note, "funding_check", overinclusive=True).traffic_light == "green"


@pytest.mark.parametrize(
    ("sentence", "found"),
    [
        ("This replication supports the conclusions of the original study.", False),
        ("Additional supporting information can be found online for this article.", False),
        ("This study was carried out with support from the city of Eindhoven.", True),
        ("The authors received financial support.", True),
    ],
)
def test_overinclusive_support_alone_is_not_funding(sentence: str, found: bool) -> None:
    mo = pc.module_run(pc.test_paper([sentence]), "funding_check", overinclusive=True)
    assert (mo.traffic_light == "green") is found


def test_declared_funding_statement() -> None:
    p = _info_paper(
        ["We ran a study."],
        funding_statement="The Wellcome Trust (1234) paid for the scanner time.",
    )
    mo = pc.module_run(p, "funding_check")
    assert mo.traffic_light == "green"
    assert mo.table["text"].tolist() == ["The Wellcome Trust (1234) paid for the scanner time."]
    assert mo.summary_table["funding_source"].tolist() == ["metadata"]
    assert mo.summary_text == "A funding statement was detected."
    assert pc.module_run(p, "funding_check", overinclusive=True).traffic_light == "green"

    # a sentence found in the text is not replaced by it, and source is "both"
    p2 = _info_paper(
        ["This research was supported by NIH grant 456."],
        funding_statement="Supported by NIH grant 456.",
    )
    mo2 = pc.module_run(p2, "funding_check")
    assert mo2.table["text"].tolist() == ["This research was supported by NIH grant 456."]
    assert mo2.summary_table["funding_source"].tolist() == ["both"]


def test_wiley_grant_award_number_and_declared_funders() -> None:
    p = pc.read(UPSTREAM_FIXTURES / "formats" / "wiley_cases.xml")
    mo = pc.module_run(p, "funding_check")
    assert mo.traffic_light == "green"
    assert mo.table["text"].tolist() == ["Test Research Council, Grant/Award Number: TRC-1"]
    assert mo.summary_table["funding_source"].tolist() == ["both"]
    assert mo.funders["funder"].tolist() == ["Test Research Council"]
    assert mo.funders["funder_doi"].tolist() == ["10.13039/501100000270"]
    assert mo.funders["award_ids"].iloc[0] == ["TRC-1", "TRC-2"]
    assert mo.summary_table["funder_n"].tolist() == [1]
    assert mo.summary_table["award_n"].tolist() == [2]

    # cleared text and cleared funding_statement: funders metadata alone still gives green
    p2 = p.copy()
    p2["text"] = p2["text"][~p2["text"]["text"].str.contains("Council|TRC", na=False)].reset_index(
        drop=True
    )
    info = p2["info"].copy()
    info["funding_statement"] = pd.Series([None] * len(info), dtype="string")
    p2["info"] = info
    mo2 = pc.module_run(p2, "funding_check")
    assert mo2.traffic_light == "green"
    assert "metadata names its funders" in mo2.summary_text
    assert mo2.summary_table["funding_source"].tolist() == ["metadata"]


@pytest.mark.parametrize(
    ("sentence", "found"),
    [
        (
            "The funders had no role in study design, data collection and analysis, "
            "decision to publish, or preparation of the manuscript.",
            True,
        ),
        ("The funding source had no involvement in the writing of the report.", True),
        ("Australian Research Council, Grant/Award Number: DP0557022", True),
        ("The Amer Cultural Foundation, Finland, supported this work.", True),
        # a helper, not a funder
        ("We thank Jo Smith, who supported the project as part of course requirements.", False),
        ("The experimenter had no role in the assignment to conditions.", False),
    ],
)
def test_funder_role_and_award_list(sentence: str, found: bool) -> None:
    assert (
        pc.module_run(pc.test_paper([sentence]), "funding_check").traffic_light == "green"
    ) is found


def test_thanks_for_money_in_both_searches() -> None:
    s1 = (
        "The authors express their appreciation to the Institute for Global Innovation "
        "for financially supporting this study."
    )
    s2 = "We thank the Research Foundation Flanders for the fellowship support."
    for s in (s1, s2):
        assert pc.module_run(pc.test_paper([s]), "funding_check").traffic_light == "green"
        assert (
            pc.module_run(pc.test_paper([s]), "funding_check", overinclusive=True).traffic_light
            == "green"
        )
    assert (
        pc.module_run(
            pc.test_paper(["We are indebted to the teachers for their support."]),
            "funding_check",
        ).traffic_light
        == "red"
    )


def test_bibr_classified_notice_is_na_by_default() -> None:
    p = _info_paper(
        ["This article has been retracted."],
        paper_type="retraction",
        paper_type_confidence=0.95,
    )
    mo = pc.module_run(p, "funding_check")
    assert mo.traffic_light == "na"
    assert mo.summary_table["notice"].tolist() == ["a retraction"]

    # low confidence does not trigger notice skip
    p_low = _info_paper(
        ["This article has been retracted."],
        paper_type="retraction",
        paper_type_confidence=0.4,
    )
    mo_low = pc.module_run(p_low, "funding_check")
    assert mo_low.traffic_light == "red"


def test_funding_from_info_match_funder_and_funder_doi_fallback() -> None:
    p = pc.test_paper(["We conducted a study."])
    p["funding"] = p["funding"].iloc[0:0]
    p["info_match"] = pd.DataFrame(
        {
            "service": ["crossref"],
            "doi": ["10.1234/x"],
            "funder": [
                [
                    {
                        "funder": "Wellcome Trust",
                        "funder_doi": "10.13039/100010269",
                        "award": ["WT-99"],
                    }
                ]
            ],
        }
    )
    mo = pc.module_run(p, "funding_check")
    assert mo.traffic_light == "green"
    funders = mo.get("funders")
    assert funders is not None
    assert funders["funder"].iloc[0] == "Wellcome Trust"
    assert funders["funder_doi"].iloc[0] == "10.13039/100010269"
    assert funders["award_ids"].iloc[0] == ["WT-99"]
