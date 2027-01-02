"""Tests for the coi_check module (and its overinclusive search, formerly coi_check_oi).

Sources: tests/testthat/test-module-declarations.R ("coi_check") and
tests/testthat/test-module-.R ("all builtin modules have essential components"),
plus unit tests of the R-faithful helpers (``agrep()`` emulation, TRE lazy
matching) whose expected values were measured with R 4.5.3 / metacheck.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import SECTION_LEVELS
from metacheck.modules.coi_check import (
    _cut_after_authors,
    agrep,
    agrepl,
    rtransparent_coi,
)

MODULES = ["coi_check", "coi_check_oi"]
FIXTURES = Path(__file__).parent / "fixtures"


def run(paper, module: str, **kwargs):  # type: ignore[no-untyped-def]
    """``module_run()``; "coi_check_oi" is coi_check(overinclusive = TRUE), which replaced the
    coi_check_oi module in metacheck 0.5."""
    if module == "coi_check_oi":
        return pc.module_run(paper, "coi_check", overinclusive=True, **kwargs)
    return pc.module_run(paper, module, **kwargs)


# -- test-module-declarations.R: "coi_check" -----------------------------------


def test_coi_listed() -> None:
    names = pc.module_list()["name"].tolist()
    assert "coi_check" in names
    # metacheck 0.5 removed coi_check_oi: it is coi_check(overinclusive = TRUE)
    assert "coi_check_oi" not in names


@pytest.mark.parametrize("module", MODULES)
def test_coi_no_coi(module: str) -> None:
    paper = pc.test_paper("There is a conflict between X and Y.")
    mo = run(paper, module)
    assert mo.traffic_light == "red"
    assert len(mo.table) == 0
    assert mo.summary_text == "No conflict of interest statement was detected."
    assert mo.report == "No conflict of interest statement was detected. Consider adding one."


@pytest.mark.parametrize("module", MODULES)
def test_coi_has_coi(module: str) -> None:
    paper = pc.test_paper("The researchers state no conflict of interest.")
    mo = run(paper, module)
    assert mo.traffic_light == "green"
    assert len(mo.table) == 1
    assert mo.table["text"].tolist() == ["The researchers state no conflict of interest."]
    assert mo.summary_text == "A conflict of interest statement was detected."
    assert mo.report[0] == "The following conflict of interest statement was detected."


@pytest.mark.parametrize("module", MODULES)
def test_coi_paperlist(module: str) -> None:
    paper = pc.PaperList(
        [
            pc.test_paper("The researchers state no conflict of interest."),
            pc.test_paper("There is a conflict between X and Y."),
        ]
    )
    mo = run(paper, module)
    assert len(mo.summary_table) == 2
    assert mo.summary_table["paper_id"].tolist() == paper.names
    # na_replace = FALSE fills the paper without a statement
    assert mo.summary_table["coi_found"].tolist() == [True, False]


# -- test-module-.R: "all builtin modules have essential components" -----------


def test_coi_essential_components() -> None:
    info = pc.module_info("coi_check")
    assert info.title == "COI Check"

    assert info.description == "Identify and extract Conflicts of Interest (COI) statements."
    assert info.details.startswith("The COI Check module uses regular expressions")
    assert info.keywords == ("general",)
    assert info.keywords[0] in SECTION_LEVELS
    assert info.requires == ()
    assert info.author == ("Daniel Lakens (\\email{d.lakens@tue.nl})",)


# -- behaviour on real papers ----------------------------------------------------


def test_coi_check_demo(demo: pc.Paper) -> None:
    mo = run(demo, "coi_check")
    assert mo.traffic_light == "green"
    assert mo.table.columns.tolist() == ["paper_id", "text"]
    assert mo.table["text"].tolist() == ["The authors declare a conflict of interest."]
    assert mo.summary_table.to_dict("list") == {
        "paper_id": ["to_err_is_human"],
        "coi_found": [True],
        "coi_source": ["text"],
        "notice": [None],
    }
    assert mo.na_replace == {"coi_found": False}


def test_coi_check_oi_demo(demo: pc.Paper) -> None:
    mo = run(demo, "coi_check_oi")
    assert mo.traffic_light == "green"
    # text_search(return = "section") columns
    assert mo.table.columns.tolist() == [
        "text",
        "text_id",
        "paragraph_id",
        "section_id",
        "page_number",
        "formatted",
        "kind",
        "paper_id",
        "header",
        "section_type",
        "place",
        "table_id",
    ]
    assert mo.table["text"].tolist() == ["The authors declare a conflict of interest."]
    assert mo.table["section_type"].tolist() == ["author_contributions"]


@pytest.mark.parametrize("module", MODULES)
def test_coi_psychsci(module: str, psychsci: pc.PaperList) -> None:
    mo = run(psychsci, module)
    assert mo.traffic_light == "green"
    assert mo.table["paper_id"].tolist() == psychsci.names
    expected = (
        "The authors declared that they had no conflicts of interest with respect to their "
        "authorship or the publication of this article."
    )
    if module == "coi_check":
        # metacheck 0.4.4.35: a section headed as a conflict of interest is the statement, with
        # its heading (#695, point 19)
        expected = "Declaration of Conflicting Interests " + expected
    assert mo.table["text"].tolist() == [expected] * 3
    assert mo.summary_table["coi_found"].tolist() == [True] * 3


@pytest.mark.parametrize("module", MODULES)
def test_coi_empty_paper(module: str) -> None:
    # an empty paper has nothing to check (metacheck 0.4: .empty_input_result())
    paper = pc.test_paper([])
    mo = run(paper, module)
    assert mo.traffic_light == "na"
    assert mo.summary_text == "There was no text to check."
    assert mo.summary_table["paper_id"].tolist() == [paper.paper_id]
    assert list(mo.summary_table.columns) == ["paper_id"]


def test_coi_check_oi_merges_section() -> None:
    paper = pc.test_paper(
        [
            "The authors declare no competing interests.",
            "Other text.",
            "Disclosure of interests: none.",
            "Financial disclosure: the conflict of interest was nil.",
        ]
    )
    mo = run(paper, "coi_check_oi")
    assert mo.table["text"].tolist() == [
        "The authors declare no competing interests. Disclosure of interests: none."
    ]


@pytest.mark.parametrize("module", MODULES)
def test_coi_references_excluded(module: str) -> None:
    # the only COI sentences are in the references: text_search() skips them
    mo = run(pc.read(FIXTURES / "coi_refs_only.json"), module)
    assert mo.traffic_light == "red"
    assert len(mo.table) == 0


def test_coi_section_headers() -> None:
    # expected values from R (metacheck at the pinned commit)
    paper = pc.read(FIXTURES / "coi_headers.json")
    # coi_check reads sentences, and (metacheck 0.4.4.35, #695 point 19) takes the first
    # paragraph under each heading that names a conflict of interest, with the heading, as the
    # statement of the paper
    mo = run(paper, "coi_check")
    assert mo.table["text"].tolist() == [
        "Conflict of Interest None. Competing Interests The authors declare none. "
        "Funding was provided by X. Declaration of interests None declared."
    ]
    # coi_check_oi also searches headers (search_header = TRUE), then merges by section
    mo = run(paper, "coi_check_oi")
    assert mo.table["text"].tolist() == [
        "None.",
        "Conflict of interest was absent.",
        "The authors declare none. Funding was provided by X.\n\nSecond paragraph here.",
        "Disclosure: none reported.",
        "None declared.",
    ]
    # R row order (one text_search() per pattern, then bind_rows); each section keeps
    # its header (metacheck's return = "section" gives NA headers, U80)
    assert mo.table["section_id"].tolist() == [3, 6, 4, 5, 7]
    assert mo.table["header"].tolist() == [
        "Conflict of Interest",
        "Financial Disclosure",
        "Competing Interests",
        "COI",
        "Declaration of interests",
    ]


@pytest.mark.parametrize("module", MODULES)
def test_coi_does_not_mutate(module: str, demo: pc.Paper) -> None:
    before = demo.text.copy()
    run(demo, module)
    pd.testing.assert_frame_equal(demo.text, before)


# -- rtransparent_coi() branches (expected values from R) -------------------------


@pytest.mark.parametrize(
    ("sentences", "expected"),
    [
        (["There is a conflict between X and Y."], ""),
        (
            ["The researchers state no conflict of interest."],
            "The researchers state no conflict of interest.",
        ),
        # short heading: the next sentence (skipping an empty one) is appended
        (["Conflict of Interest", "", "None."], "Conflict of Interest None."),
        (
            ["Competing interests", "The authors declare", "no competing interests exist"],
            "Competing interests The authors declare no competing interests exist",
        ),
        # U97: nothing past the last sentence is pasted (metacheck appends "NA")
        (
            ["Results were clear.", "Conflicts of interest", "The authors declare none"],
            "Conflicts of interest The authors declare none",
        ),
        (["Methods were standard.", "Conflict of Interest", ""], "Conflict of Interest"),
        (["Disclosure", "Nothing"], "Disclosure Nothing"),
        (["Patient information disclosure was handled by the hospital."], ""),
        (["Financial disclosure: The study was funded by X."], ""),
        (["Conflicts of interest. Conflicts of interest."], "Conflicts of interest."),
        (["Conflict of interest: None. Other text follows here."], "Conflict of interest: None."),
        # U95: every "None/No/Nil" alternative stops after the full stop (metacheck
        # keeps only groups 1-4, so "Nil.", "No.", "None mentioned." emptied the text)
        (["Conflict of interest: Nil. Other text follows."], "Conflict of interest: Nil."),
        (["conflict of interest: nil. More text here."], "conflict of interest: nil."),
        (
            ["Competing interests: None mentioned. More text."],
            "Competing interests: None mentioned.",
        ),
        (["Competing interests: No. More text."], "Competing interests: No."),
        (
            ["Acknowledgements We thank X. The authors declare no competing interests."],
            "The authors declare no competing interests.",
        ),
        (
            [
                "No conflicts of interest. Also the note: The authors declare no conflict of interest"
            ],
            "No conflicts of interest.",
        ),
        # agrep() is approximate: a misspelled "confict" is found, then dropped
        (["A confict of interest arises here"], ""),
        (
            [
                "Conflict of interest:",
                "Author A has received fees.",
                "Author B holds shares.",
                "Disclosure: none.",
            ],
            "Conflict of interest: Author A has received fees. Author B holds shares. Disclosure: none.",
        ),
    ],
)
def test_rtransparent_coi(sentences: list[str], expected: str) -> None:
    assert rtransparent_coi(sentences) == expected


def test_rtransparent_coi_heading_last_sentence() -> None:
    # U97: metacheck stops on if (nchar(NA) == 0); the heading is the statement found
    assert (
        rtransparent_coi(["Participants were recruited online.", "Conflict of interest"])
        == "Conflict of interest"
    )
    res = run(pc.test_paper(["Conflict of interest"]), "coi_check")
    assert res.traffic_light == "green"
    assert res.table["text"].tolist() == ["Conflict of interest"]


def test_coi_check_nil_statement_found() -> None:
    # U95: metacheck drops "Conflict of interest: Nil." and reports no statement (red)
    res = run(pc.test_paper(["Conflict of interest: Nil. Other text."]), "coi_check")
    assert res.traffic_light == "green"
    assert res.table["text"].tolist() == ["Conflict of interest: Nil."]


def test_rtransparent_coi_empty() -> None:
    assert rtransparent_coi([]) == ""


def test_coi_check_rejects_self_disclosure_study_prose_and_keeps_real_disclosures() -> None:
    """Regression for 10.1186_s40359-026-05129-6: study-topic self-disclosure is not a COI."""
    prose = [
        "Close relationships rely on escalating self-disclosure.",
        "Disclosure = Depth of self-disclosure, Further Interaction = Desire for Further Interaction, "
        "Closeness = Interpersonal closeness; N = 124 (Male = 60, Female = 64).",
        "Disclosure of a concealed stigma improved well-being.",
    ]
    assert rtransparent_coi(prose) == ""
    mo = run(pc.test_paper(prose), "coi_check")
    assert mo.traffic_light == "red"
    assert len(mo.table) == 0

    # Real COI disclosure statements continue to be detected cleanly.
    for real in [
        ["Disclosures: None."],
        ["Disclosure: The authors have nothing to disclose."],
        ["Disclosure The authors report no relevant financial ties."],
        ["Author disclosures: Dr. Smith received consulting fees from Acme Corp."],
    ]:
        out = run(pc.test_paper(real), "coi_check")
        assert out.traffic_light == "green", real
        assert len(out.table) == 1, real


# -- agrep() emulation (expected values from R's agrep/agrepl) --------------------


def test_agrepl_matches_r() -> None:
    x = ["bcdef", "abdef", "abXdef", "aXbcdef", "acbdef", "abc", "Abcdef", "xbcdex"]
    assert agrepl("abcdef", x) == [True, True, True, True, False, False, True, False]
    x = ["conflict", "onflict", "CONFLICT", "cOnflict", "Conflicts", "flict"]
    assert agrepl("Conflict", x) == [True, True, False, False, True, False]
    # fixed = TRUE: regex metacharacters are literal
    x = [
        "no conflict",
        "no.{0,20}conflict",
        "no.{0,2}conflict",
        "no.{0,20}onflict",
        "No.{0,20}Conflict",
    ]
    assert agrepl("no.{0,20}conflict", x, ignore_case=True) == [False, True, True, True, True]
    x = ["interest.", "interest.{0,1}[.:;,]", "interest{0,1}[.:;,]", "interest.{0,1}[.:,]"]
    assert agrepl("interest.{0,1}[.:;,]", x, ignore_case=True) == [False, True, True, True]
    x = ["Conflict of Interest", "conflicts of interests", "conflict  interest", "confli of inter"]
    assert agrep("conflict of interest", x, ignore_case=True) == [1, 2, 3]


def test_agrepl_na_and_scalar() -> None:
    assert agrepl("author", None) is False
    assert agrepl("author", "The AUTHORS") is False
    assert agrepl("author", "The Authors") is True  # one substitution (A -> a)
    assert agrepl("author", "The Authors", ignore_case=True) is True
    assert agrep("author", ["x", None, "authr"], ignore_case=True) == [3]


def test_agrepl_short_patterns() -> None:
    # k = ceiling(0.1 * 1) = 1: every non-NA string (even "") is within one edit
    assert agrepl("a", ["", "b", None, "xyz"]) == [True, True, False, True]
    assert agrep("a", ["", "b", None, "xyz"]) == [1, 2, 4]
    assert agrepl("a", "") is True
    assert agrepl("ab", ["", "b", "x", "xy"]) == [False, True, False, False]


def test_agrepl_repeated_pieces() -> None:
    # the pigeonhole pieces of this pattern are all "abab" (offsets 0, 4 and 8)
    x = [
        "xxabababababyy",
        "ababab",
        "abababababa",
        "abababXabababa",
        "abXbabXbabab",
        "babababababa",
        "aabbaabbaabb",
    ]
    assert agrepl("abababababab", x) == [True, False, True, True, True, True, False]


def test_agrep_does_not_match_across_elements() -> None:
    # the batched prefilter joins the elements; a match must not span two of them
    x = ["xx conflict of inte", "rest yy", None, "conflict of interest"]
    assert agrep("conflict of interest", x, ignore_case=True) == [4]
    x = ["conflict of", "interest", "CONFLICT OF INTERST"]
    assert agrep("conflict of interest", x, ignore_case=True) == [3]


def test_agrepl_only_ascii_case_folding() -> None:
    # TRE compares text characters with the pattern letter's lower/upper case only
    assert agrepl("kelvin", "Kelvin", ignore_case=True) is True  # one substitution
    assert agrepl("ab", "KK", ignore_case=True) is False


# -- TRE lazy quantifiers ---------------------------------------------------------


def test_cut_after_authors_uses_tre_minimal_end() -> None:
    # a backtracking engine would stop at the *last* ". X" after the last "interest"
    s = "Interest. The authors declare no conflict of interest in A. B. C interest. D. E"
    assert _cut_after_authors(s) == "Interest. The authors declare no conflict of interest in A."
    # the first alternative that matches wins, even with a later end
    s = "No competing financial interest. X. The authors declare no conflict of interest. Y z."
    assert _cut_after_authors(s) == (
        "No competing financial interest. X. The authors declare no conflict of interest."
    )
    s = "The author has no competing interest. A. B. The authors declare no conflict of interest. Y z."
    assert _cut_after_authors(s) == "The author has no competing interest."
    assert _cut_after_authors("No match here. At all.") == "No match here. At all."


# -- metacheck 0.4.4.35 (#695, point 19): the section headed as a conflict of interest ----------


def _coi_paper(header: str, paragraphs: list[str]) -> pc.Paper:
    p = pc.test_paper(["We ran a study.", *paragraphs])
    n = len(paragraphs)
    p.text["section_id"] = pd.Series([1.0] + [2.0] * n, dtype="float64")
    p.text["paragraph_id"] = pd.Series([1.0] + [float(i + 2) for i in range(n)], dtype="float64")
    p.section = pd.DataFrame(
        {
            "section_id": pd.Series([1.0, 2.0], dtype="float64"),
            "header": pd.Series(["Method", header], dtype="string"),
            "parent_section_id": pd.Series([pd.NA, pd.NA], dtype="Int64"),
            "section_type": pd.Series(["unknown", "unknown"], dtype="string"),
            "classification_score": pd.Series([0.0, 0.0], dtype="float64"),
        }
    )
    return p


def test_coi_check_takes_the_statement_under_a_conflict_of_interest_heading() -> None:
    # a statement without the words "conflict of interest" ("None declared.") under such a
    # heading was missed; only the section's first paragraph is taken, and a bare "Disclosure"
    # heading counts only when it is about interests
    mo = run(
        _coi_paper("Conflicts of Interest", ["None declared.", "Publisher's note: maps."]),
        "coi_check",
    )
    assert mo.traffic_light == "green"
    assert mo.table["text"].tolist() == ["Conflicts of Interest None declared."]
    # letters split apart by the PDF reading
    mo = run(_coi_paper("Co n fli c t o f i nte r e s t", ["None."]), "coi_check")
    assert mo.traffic_light == "green"
    mo = run(
        _coi_paper("Disclosure", ["The authors have no financial ties to report."]), "coi_check"
    )
    assert mo.traffic_light == "green"
    mo = run(
        _coi_paper(
            "Disclosure",
            ["Statement of inclusion: our study brings together authors from several countries."],
        ),
        "coi_check",
    )
    assert mo.traffic_light == "red"
    mo = run(_coi_paper("Financial disclosure", ["None."]), "coi_check")
    assert mo.traffic_light == "red"


def test_coi_empty_heading_can_recover_a_printed_detached_statement() -> None:
    answer = "The authors declare that they have no conflicts of interest."
    p = _coi_paper("Conflict of interest", [answer])
    p.text["section_id"] = [1.0, 1.0]
    p.info["coi_statement"] = answer
    assert run(p, "coi_check").table["text"].tolist() == ["Conflict of interest " + answer]
    p.info["coi_statement"] = "A different author's conflicts of interest."
    assert run(p, "coi_check").table["text"].tolist() == ["Conflict of interest"]


def test_coi_skips_a_page_pointer_only_with_another_declaration() -> None:
    p = _coi_paper("Competing interests", ["None declared."])
    p.section.loc[0, "header"] = "Competing interest: See page 12"
    p.text.loc[0, "section_id"] = pd.NA
    assert run(p, "coi_check").table["text"].tolist() == ["Competing interests None declared."]
    p.section.loc[0, "header"] = "Competing interest: A consults for a company. See page 12"
    assert "A consults" in run(p, "coi_check").table["text"].iloc[0]


def test_coi_check_report_shows_at_most_5_sentences_and_1000_characters() -> None:
    # the reading can let the paragraph under the heading run on into an appendix's tables; the
    # table keeps the whole statement
    from metacheck.modules.coi_check import _coi_short_text

    tables = [f"Table A{i} lists values." for i in range(1, 9)]
    p = pc.test_paper(["We ran a study.", "None declared.", *tables])
    p.text["section_id"] = pd.Series([1.0] + [2.0] * 9, dtype="float64")
    p.text["paragraph_id"] = pd.Series([1.0] + [2.0] * 9, dtype="float64")
    p.section = _coi_paper("Conflict of interest", ["x"]).section
    mo = run(p, "coi_check")
    shown = " ".join(str(x) for x in mo.report[1].data.iloc[:, 0])
    assert "Table A4 lists values.…" in shown
    assert "Table A5" not in shown
    assert "Table A8" in mo.table["text"].iloc[0]
    long = _coi_short_text(["Conflict of interest " + "x" * 1500])
    assert len(long[0]) == 1000


def test_coi_check_text_rows_without_a_section_id() -> None:
    # a text row with no section id (a PDF reading's front matter) is no match for a
    # conflict-of-interest section and must not stop the module
    p = _coi_paper("Conflict of interest", ["None declared."])
    p.text["section_id"] = pd.Series([pd.NA, 2.0], dtype="Float64")
    mo = run(p, "coi_check")
    assert mo.table["text"].tolist() == ["Conflict of interest None declared."]


# -- test-module-coi_check.R (metacheck 0.5) ------------------------------------


def _with_info(text: object, **info: object) -> pc.Paper:
    from tests.mod_coi.parity_support import statement_paper

    return statement_paper(text, **info)


@pytest.mark.parametrize("overinclusive", [False, True])
def test_coi_declared_statement_wins(overinclusive: bool) -> None:
    # no sentence about interests in the text; the publisher's XML declares one
    p = pc.test_paper("We ran a study.")
    assert pc.module_run(p, "coi_check", overinclusive=overinclusive).traffic_light == "red"
    p = _with_info("We ran a study.", coi_statement="None.")
    mo = pc.module_run(p, "coi_check", overinclusive=overinclusive)
    assert mo.traffic_light == "green"
    assert mo.table["text"].tolist() == ["None."]
    assert mo.summary_table["coi_source"].tolist() == ["metadata"]


def test_coi_source_both_and_text() -> None:
    upstream = Path(__file__).parents[2] / "upstream" / "metacheck" / "tests" / "testthat"
    p = pc.read(upstream / "fixtures" / "formats" / "jats_cases.xml")
    assert pc.module_run(p, "coi_check").summary_table["coi_source"].tolist() == ["both"]
    g = pc.test_paper("The authors declare no conflict of interest.")
    assert pc.module_run(g, "coi_check").summary_table["coi_source"].tolist() == ["text"]


@pytest.mark.parametrize("overinclusive", [False, True])
def test_coi_notice_needs_no_statement(overinclusive: bool) -> None:
    p = _with_info("In the original article, Table 1 was wrong.", article_type="correction")
    mo = pc.module_run(p, "coi_check", overinclusive=overinclusive)
    assert mo.traffic_light == "na"
    assert "this is a correction notice" in mo.summary_text
    # a statement that is there is still reported
    p = _with_info("The authors declare no conflict of interest.", article_type="correction")
    assert pc.module_run(p, "coi_check", overinclusive=overinclusive).traffic_light == "green"


def test_coi_notice_rule_per_paper() -> None:
    from tests.mod_coi.parity_support import statement_papers

    corr = {"article_type": "correction"}
    two = statement_papers(
        [
            {"text": "Table 1 was wrong.", "paper_id": "n1", **corr},
            {"text": "Table 2 was wrong.", "paper_id": "n2", **corr},
        ]
    )
    mo = pc.module_run(two, "coi_check")
    assert mo.traffic_light == "na"
    assert "all 2 papers are notices" in mo.summary_text
    assert mo.summary_table["notice"].tolist() == ["a correction notice"] * 2
    assert mo.summary_table["coi_found"].tolist() == [False, False]
    mixed = statement_papers(
        [
            {"text": "Table 1 was wrong.", "paper_id": "n1", **corr},
            {"text": "We ran a study.", "paper_id": "a1"},
        ]
    )
    mo = pc.module_run(mixed, "coi_check")
    assert mo.traffic_light == "red"
    assert mo.summary_table["notice"].fillna("NA").tolist() == ["a correction notice", "NA"]


def test_coi_overinclusive_keeps_header() -> None:
    g = pc.test_paper(["The authors declare no conflict of interest.", "We ran a study."])
    mo = pc.module_run(g, "coi_check", overinclusive=True)
    assert mo.traffic_light == "green"
    assert "header" in mo.table.columns
    assert mo.summary_table["coi_source"].tolist() == ["text"]


def test_coi_ignores_noisy_grobid_conflict_div(tmp_path: Path) -> None:
    # GROBID tags AI statements, consent, abbreviations and appendices as <div type="conflict">,
    # which grobid_bibr12 maps to section_type="coi"; coi_check must not replace or pollute the
    # real COI statement (or false-positive on an appendix) with those sections.
    tei_ai = tmp_path / "ai_in_conflict.xml"
    tei_ai.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc><titleStmt><title>Test</title></titleStmt></fileDesc>
    <encodingDesc><appInfo>
      <application ident="GROBID" version="0.9.1" when="2026-01-01T00:00+0000"/>
    </appInfo></encodingDesc>
  </teiHeader>
  <text>
    <body><div><head>Introduction</head><p>We studied treatment outcomes.</p></div></body>
    <back>
      <div type="conflict">
        <div><head>Declaration of Generative AI</head>
          <p>ChatGPT was used to refine the clarity of the text.</p></div>
      </div>
      <div type="annex">
        <div><head>Ethical statement</head>
          <p>The authors have no conflicts of interest to disclose.</p></div>
      </div>
    </back>
  </text>
</TEI>""",
        encoding="utf-8",
    )
    mo_ai = pc.module_run(pc.read(tei_ai), "coi_check")
    assert mo_ai.traffic_light == "green"
    assert mo_ai.table["text"].tolist() == [
        "The authors have no conflicts of interest to disclose."
    ]

    tei_app = tmp_path / "appendix_in_conflict.xml"
    tei_app.write_text(
        """<?xml version="1.0" encoding="UTF-8"?>
<TEI xmlns="http://www.tei-c.org/ns/1.0">
  <teiHeader>
    <fileDesc><titleStmt><title>Test</title></titleStmt></fileDesc>
    <encodingDesc><appInfo>
      <application ident="GROBID" version="0.9.1" when="2026-01-01T00:00+0000"/>
    </appInfo></encodingDesc>
  </teiHeader>
  <text>
    <body><div><head>Introduction</head><p>We studied user requirements.</p></div></body>
    <back>
      <div type="conflict">
        <div><head>Multimedia Appendix 1</head>
          <p>Workshop protocol and poll findings.</p></div>
      </div>
    </back>
  </text>
</TEI>""",
        encoding="utf-8",
    )
    for overinclusive in (False, True):
        mo_app = pc.module_run(pc.read(tei_app), "coi_check", overinclusive=overinclusive)
        assert mo_app.traffic_light == "red"
        assert len(mo_app.table) == 0


def test_coi_section_type_does_not_override_headings_or_pull_financial_disclosure() -> None:
    # bibr can tag "Financial Disclosure" (funding) or a results subsection mentioning
    # "Disclosure" with section_type="coi"; these must not override or pollute the COI statement.
    p = pc.test_paper(
        [
            "No funding or sponsorship was received for this study.",
            "The authors have no conflict of interest.",
        ]
    )
    p.text["section_id"] = pd.Series([1, 2], dtype="Int64")
    p.text["paragraph_id"] = pd.Series([1, 2], dtype="Int64")
    p.section = pd.DataFrame(
        {
            "section_id": pd.Series([1, 2], dtype="Int64"),
            "header": pd.Series(["Financial Disclosure", "Conflict of Interest"], dtype="string"),
            "section_type": pd.Series(["coi", "coi"], dtype="string"),
        }
    )
    mo = pc.module_run(p, "coi_check")
    assert mo.table["text"].tolist() == [
        "Conflict of Interest The authors have no conflict of interest."
    ]

    p2 = pc.test_paper(
        [
            "Residents learned a structured framework for delivering the diagnosis.",
            "The authors declare no conflicts of interest.",
        ]
    )
    p2.text["section_id"] = pd.Series([1, 2], dtype="Int64")
    p2.text["paragraph_id"] = pd.Series([1, 2], dtype="Int64")
    p2.section = pd.DataFrame(
        {
            "section_id": pd.Series([1, 2], dtype="Int64"),
            "header": pd.Series(
                ["Meta-Theme 1: Framework for Diagnostic Disclosure", "Notes"], dtype="string"
            ),
            "section_type": pd.Series(["coi", "unknown"], dtype="string"),
        }
    )
    mo2 = pc.module_run(p2, "coi_check")
    assert mo2.table["text"].tolist() == ["The authors declare no conflicts of interest."]

    # Financial Disclosure tagged section_type="coi" must not trigger the fallback either.
    p3 = pc.test_paper(["No funding or sponsorship was received for this study."])
    p3.text["section_id"] = pd.Series([1], dtype="Int64")
    p3.text["paragraph_id"] = pd.Series([1], dtype="Int64")
    p3.section = pd.DataFrame(
        {
            "section_id": pd.Series([1], dtype="Int64"),
            "header": pd.Series(["Financial Disclosure"], dtype="string"),
            "section_type": pd.Series(["coi"], dtype="string"),
        }
    )
    assert pc.module_run(p3, "coi_check").traffic_light == "red"


@pytest.mark.parametrize(
    "statement",
    [
        "The authors report no relevant disclosures.",
        "The authors have no disclosures.",
        "The authors have nothing to disclose.",
        "None.",
    ],
)
def test_coi_check_nothing_to_disclose_under_a_disclosure_heading(statement: str) -> None:
    # fixed in pytacheck (U287): the statement of Neurology and its sister journals names no
    # interest, so the looser search showed other sentences with "disclosure" as the statement
    p = _coi_paper("Disclosure", [statement])
    p.text["text"] = pd.Series(
        ["We offer a framework for diagnostic disclosure in competing health systems.", statement],
        index=p.text.index,
        dtype="string",
    )
    mo = run(p, "coi_check")
    assert mo.traffic_light == "green"
    assert mo.table["text"].tolist() == [f"Disclosure {statement}"]


def test_coi_check_another_statement_under_a_disclosure_heading() -> None:
    text = "Nonetheless, our study brings together authors from several countries."
    assert run(_coi_paper("Disclosure", [text]), "coi_check").traffic_light == "red"


# -- sections that Grobid or bibr marks as a conflict of interest, and other headings ----------


def _coi_sections(
    *sections: tuple[str | None, list[str], str], producer: str | None = None
) -> pc.Paper:
    """A paper with these sections: the heading, the paragraphs and the section type."""
    p = pc.test_paper(["We ran a study.", *(t for _, texts, _ in sections for t in texts)])
    ids = [1, *(i for i, (_, texts, _) in enumerate(sections, 2) for _ in texts)]
    p.text["section_id"] = pd.Series(ids, dtype="Int64")
    p.text["paragraph_id"] = pd.Series(range(1, len(ids) + 1), dtype="Int64")
    p.section = pd.DataFrame(
        {
            "section_id": pd.Series(range(1, len(sections) + 2), dtype="Int64"),
            "header": pd.Series(["Method", *(h for h, _, _ in sections)], dtype="string"),
            "section_type": pd.Series(["method", *(t for _, _, t in sections)], dtype="string"),
        }
    )
    if producer is not None:
        p["extraction"] = {"producer": {"name": producer}}
    return p


@pytest.mark.parametrize(
    "header", ["Conficts of Interest", "Con\ufb02icts of Interest", "Conicts of Interest"]
)
def test_coi_heading_whose_ligature_was_read_wrongly(header: str) -> None:
    # 10.1155/vmi/5904370: the section "Disclosure" was shown instead
    disclosure = "No funding source had any role in the study."
    p = _coi_sections(
        ("Disclosure", [disclosure], "unknown"),
        (header, ["The authors declare no conficts of interest."], "unknown"),
    )
    assert run(p, "coi_check").table["text"].tolist() == [
        f"Disclosure {disclosure} {header} The authors declare no conficts of interest."
    ]


@pytest.mark.parametrize(
    "header",
    [
        "Statement of Interest",
        "Author Disclosures",
        "Authors' Disclosure Statement",
        "Potential conflicts",
        "Relationships and Activities",
        "Interessenkonflikt",
        "Conflict of Interest/Financial Disclosures",
        "Financial Disclosures and Conflict of Interest",
    ],
)
def test_coi_more_headings_of_the_statement(header: str) -> None:
    # the statement names no "conflict of interest", so the sentence search found another sentence
    p = _coi_sections(
        ("Procedure", ["Participants could disclose a conflict of interest."], "unknown"),
        (header, ["J.S. is an employee of Pfizer."], "coi"),
    )
    assert run(p, "coi_check").table["text"].tolist() == [
        f"{header} J.S. is an employee of Pfizer."
    ]


@pytest.mark.parametrize(
    ("text", "green"),
    [
        ("None of the experiments in this article was preregistered.", False),
        ("None of the data have been published before.", False),
        ("Nothing in this manuscript was written with artificial intelligence.", False),
        ("None", True),
        ("None declared.", True),
        ("None for all authors.", True),
        ("Nothing to disclose.", True),
        ("None of the authors has anything to disclose.", True),
        ("None of the named authors have relevant relationships.", True),
    ],
)
def test_coi_none_under_a_disclosure_heading_is_the_whole_answer(text: str, green: bool) -> None:
    mo = run(_coi_paper("Disclosures", [text]), "coi_check")
    assert mo.traffic_light == ("green" if green else "red")


@pytest.mark.parametrize(
    ("header", "text"),
    [
        ("Consent to participate", "Informed consent was obtained from all patients."),
        ("Abbreviations", "MRI, magnetic resonance imaging."),
        ("Financial Disclosure", "This study was funded by the NIH."),
        ("Financial Disclosure", "The authors received no financial support for this article."),
    ],
)
def test_coi_section_that_bibr_marks_wrongly_is_no_statement(header: str, text: str) -> None:
    mo = run(_coi_sections((header, [text], "coi")), "coi_check")
    assert mo.traffic_light == "red"
    assert len(mo.table) == 0


@pytest.mark.parametrize(
    ("header", "text"),
    [
        ("Notes", "The authors report nothing to declare."),
        ("Transparency statement", "J.S. holds a patent on the device."),
        ("Financial Disclosures", "None reported."),
        ("Financial Disclosure", "The authors have no financial relationships to disclose."),
    ],
)
def test_coi_section_that_bibr_marks_rightly_is_the_statement(header: str, text: str) -> None:
    mo = run(_coi_sections((header, [text], "coi")), "coi_check")
    assert mo.table["text"].tolist() == [f"{header} {text}"]
    assert mo.summary_table["coi_source"].tolist() == ["text"]


@pytest.mark.parametrize("sign", ["producer", "input_format"])
def test_coi_section_that_grobid_marks_is_no_statement(sign: str) -> None:
    # read beside its PDF, a TEI file has the input format "pdf"; a TEI file without
    # <application> has no producer
    p = _coi_sections(("Notes", ["The authors report nothing to declare."], "coi"))
    if sign == "producer":
        p["extraction"] = {"producer": {"name": "grobid"}}
        p.info["input_format"] = pd.Series(["pdf"], dtype="string")
    else:
        p["extraction"] = {"producer": {"name": "unknown"}}
        p.info["input_format"] = pd.Series(["tei"], dtype="string")
    assert run(p, "coi_check").traffic_light == "red"


def test_coi_paragraph_that_starts_with_the_heading_is_shown_whole() -> None:
    # U293, 10.1186/s12873-026-01871-7 and 10.1186/s40635-026-01005-0: Grobid gives the section no
    # heading, and the sentence search left out the end
    for sentences in (
        [
            "Competing interests S.S. and D.N.: The department holds general research agreements "
            "with Siemens Healthineers, not specifically related to this research.",
            "Others: None stated.",
        ],
        [
            "Competing interests F.Z. and K.S. are inventors of this algorithm and are listed on "
            "U.S. Provisional Patent Application No. 63/823,284, filed June 13, 2025; U.S. "
            "Provisional Patent",
        ],
    ):
        p = _coi_sections((None, sentences, "coi"), producer="grobid")
        p.text["paragraph_id"] = pd.Series([1, *(2 for _ in sentences)], dtype="Int64")
        assert run(p, "coi_check").table["text"].tolist() == [" ".join(sentences)]


def test_coi_sentence_of_another_paragraph_is_kept() -> None:
    # 10.1007/s12016-026-09219-6: the search also finds the sentence of the next paragraph
    named = "Competing Interest F.C. reports personal fees from Acme outside the submitted work."
    others = "All other authors report no conflicts of interest related to this work."
    p = _coi_sections((None, [named, others], "coi"), producer="grobid")
    assert run(p, "coi_check").table["text"].tolist() == [f"{named} {others}"]


def test_coi_marked_section_without_the_words_of_a_heading_is_no_statement() -> None:
    p = _coi_sections(
        (None, ["Declaration of Generative AI The authors used ChatGPT."], "coi"),
        producer="grobid",
    )
    assert run(p, "coi_check").traffic_light == "red"


def test_rtransparent_coi_no_of_a_number_is_not_the_end() -> None:
    # U293
    s = ["Competing interests: A.B. holds patent No. 123.", "C.D. has a conflict of interest too."]
    assert rtransparent_coi(s) == " ".join(s)
    s = ["Competing interests: patent No. US10123456 is held by A.B."]
    assert rtransparent_coi(s) == s[0]
    assert rtransparent_coi(["Conflict of interest: No. Funding: None"]) == (
        "Conflict of interest: No."
    )
