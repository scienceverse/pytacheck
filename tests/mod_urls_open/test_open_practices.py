"""Tests for the open_practices module.

Ports of metacheck's tests/testthat/test-module-open-practices.R, plus checks
of the branches (traffic lights, reports) and of the row prefilter, which
must never change the result of the R search chains.
"""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.core.errors import PytacheckWarning
from metacheck.module import SECTION_LEVELS, ModuleError

MODULE = "open_practices"


def run(paper: object) -> pc.ModuleOutput:
    return pc.module_run(paper, MODULE)


# test-module-open-practices.R ---------------------------------------------


def test_open_practices_listed() -> None:
    assert MODULE in pc.module_list()["name"].tolist()


def test_essential_components() -> None:
    info = pc.module_info(MODULE)
    assert info.title == "Open Practices Check"
    assert info.description.startswith("This module searches for open data")
    assert info.details.startswith("It is much faster than the previous ODDPub")
    assert info.keywords == ("general",)
    assert info.keywords[0] in SECTION_LEVELS
    assert info.requires == ()


def test_single_paper(demo: pc.Paper) -> None:
    mo = run(demo)
    assert mo.traffic_light == "green"
    assert mo.table["data"].any()
    assert mo.table["code"].any()
    assert not mo.table["materials"].any()
    assert mo.table["prereg"].any()


def test_paperlist() -> None:
    paper = pc.PaperList(
        [
            pc.test_paper(["Open code is available at https://github.com/repo/mine."]),
            pc.test_paper(["Data available upon request."]),
        ]
    )
    mo = run(paper)
    assert len(mo.table) == len(paper)
    assert mo.table["data"].tolist() == [False, True]
    assert mo.table["code"].tolist() == [True, False]
    assert mo.table["on_request"].tolist() == [False, True]

    # on request is flagged, but is not open sharing
    assert mo.summary_table["data_open"].tolist() == [False, False]
    assert mo.summary_table["on_request"].tolist() == [False, True]
    assert mo.traffic_light == "info"

    # unless the same sentence also names a repository
    paper1 = pc.test_paper(["Data are available at https://osf.io/hk4yq/; raw data on request."])
    mo = run(paper1)
    assert mo.summary_table["data_open"].tolist() == [True]
    assert mo.traffic_light == "yellow"


def test_only_open_data() -> None:
    paper = pc.test_paper(
        [
            "Data for all experiments have been made publicly available on OSF at "
            "https://osf.io/hk4yq/."
        ]
    )
    mo = run(paper)
    assert mo.table["data"].tolist() == [True]
    assert mo.traffic_light == "yellow"
    assert mo.summary_text == "Shared data detected."
    # U83: metacheck's report says "not reconized"
    assert mo.report[1] == (
        "We did not detect open sharing of code, which could be because there is no code "
        "related to this article, or the repository is not recognized by our code. If there "
        "is code, please consider sharing it in a repository."
    )


def test_only_open_code() -> None:
    statements = [
        "The computer code for the analyses reported here can be accessed at the Open "
        "Science Framework (https://osf.io/geq9x/).",
        "All analysis code for this study has been made publicly available via the Open "
        "Science Framework and can be accessed at https://osf.io/geq9x/.",
    ]
    mo = run(pc.test_paper(statements))
    assert mo.table["data"].tolist() == [False, False]
    assert mo.table["code"].tolist() == [True, True]
    assert mo.table["text"].tolist() == statements
    assert mo.summary_table["data_open"].tolist() == [False]
    assert mo.summary_table["code_open"].tolist() == [True]
    assert mo.traffic_light == "yellow"
    assert mo.summary_text == "Shared code detected."


def test_open_data_and_code() -> None:
    paper = pc.test_paper(
        [
            "The data and code to reproduce the findings of this study are available at the "
            "Open Science Framework at https://osf.io/abcde."
        ]
    )
    mo = run(paper)
    assert mo.table["data"].tolist() == [True]
    assert mo.table["code"].tolist() == [True]
    assert mo.summary_table["data_open"].tolist() == [True]
    assert mo.summary_table["code_open"].tolist() == [True]
    assert mo.traffic_light == "green"


def test_no_matches_argument_of_length_zero(psychsci: pc.PaperList) -> None:
    # R uses psychsci$`0956797617714811` (not in the fixtures); this fixture
    # paper also has no open-practices statements.
    paper = psychsci["0956797613520608"]
    mo = run(paper)
    assert len(mo.table) == 0
    assert mo.summary_table["data_open"].tolist() == [False]
    assert mo.summary_table["code_open"].tolist() == [False]
    assert mo.traffic_light == "yellow"


# branches -------------------------------------------------------------------


def test_no_statements_report() -> None:
    mo = run(pc.test_paper(["Nothing here.", "Or here."]))
    assert mo.traffic_light == "yellow"
    assert mo.summary_text == "Neither shared data nor code detected."
    # a single paper gets the "not detected" reports of data and code (metacheck 0.4)
    assert mo.report == [
        "We did not detect open sharing of data, which could be because there is no data "
        "related to this article, or the repository is not recognized by our code. If there "
        "is data, please consider sharing it in a repository.",
        "We did not detect open sharing of code, which could be because there is no code "
        "related to this article, or the repository is not recognized by our code. If there "
        "is code, please consider sharing it in a repository.",
    ]
    assert mo.na_replace == {"data_open": False, "code_open": False}
    st = mo.summary_table
    # metacheck 0.5.2: the sharing kinds, the data availability statement, badges,
    # licence and contributions follow the flags and statements
    assert st.columns.tolist()[:6] == [
        "paper_id",
        "data_open",
        "code_open",
        "materials_open",
        "prereg_open",
        "on_request",
    ]
    assert "no_data" not in st.columns  # D83's column is gone (metacheck 0.5.1 reads the statement)
    assert st["data_statement_kind"].tolist() == ["none"]
    assert st["data_open"].tolist() == [False]
    # a paper without a flagged sentence has FALSE, not NA, in every flag (U106)
    assert st["materials_open"].tolist() == [False]
    assert st["on_request"].tolist() == [False]


def test_empty_paper() -> None:
    # metacheck 0.4: a paper with no text and no references has nothing to check
    paper = pc.paper()
    mo = run(paper)
    assert mo.traffic_light == "na"
    assert mo.summary_text == "There was no text to check."
    assert mo.summary_table["paper_id"].tolist() == [paper.paper_id]
    assert mo.summary_table.columns.tolist() == ["paper_id"]


def test_on_request_report() -> None:
    texts = [
        "The analysis code is available on GitHub at https://github.com/me/code.",
        "The data are available from the corresponding author on reasonable request.",
        "Materials can be shared by request.",
    ]
    mo = run(pc.test_paper(texts))
    # metacheck 0.5.1: data that are only on request make the light red
    assert mo.traffic_light == "red"
    assert mo.summary_text == "Shared code detected; data is available only on request."
    assert mo.summary_table["data_on_request"].tolist() == [True]
    # U107: one paragraph quotes every on-request sentence (metacheck: one each)
    assert len(mo.report) == 3
    assert mo.report[0].startswith("We did not detect open sharing of data")
    assert mo.report[1] == (
        "Code was openly shared for this article, based on the following text:\n\n> " + texts[0]
    )
    assert mo.report[2].startswith("Data available upon request is too often not available")
    assert mo.report[2].endswith("> " + texts[1] + "\n\n> " + texts[2])


def test_on_request_ignores_case() -> None:
    # U107: "ON REQUEST" passes the (case-insensitive) repository search, so it is
    # flagged too (metacheck's case-sensitive grepl() missed it)
    mo = run(pc.test_paper(["Analysis scripts are available ON REQUEST."]))
    assert mo.table["on_request"].tolist() == [True]
    assert mo.traffic_light == "yellow"
    assert (
        mo.summary_text == "Neither shared data nor code detected; some sharing is only on request."
    )


def test_lowercase_r_is_not_a_code_word() -> None:
    # U107: metacheck searched \bR\b ignoring case, so "r(76) = .10" or "osf.io/r" made
    # a code statement
    texts = [
        "Scores were correlated, r(76) = .10 (see https://osf.io/abc).",
        "The R2 values are available at https://osf.io/r.",
        "R scripts are available at https://osf.io/xyz.",
    ]
    mo = run(pc.test_paper(texts))
    assert mo.summary_table["code_statements"].iloc[0] == [texts[2]]


def test_statements_columns(demo: pc.Paper) -> None:
    st = run(demo).summary_table
    assert st["materials_statements"].tolist() == [None]
    data = st["data_statements"].iloc[0]
    assert isinstance(data, list)
    assert len(data) == len(set(data)) == 3
    assert st["prereg_open"].tolist() == [True]


def test_paperlist_single_summary_row() -> None:
    # U106: only one paper has statements, but a list gets the paper-list summary
    # (metacheck: the single-paper branch, "Shared data detected; ...", red)
    paper = pc.PaperList(
        [
            pc.test_paper(["Nothing to see."]),
            pc.test_paper(
                ["Data are available at https://osf.io/abc.", "Data are also available on request."]
            ),
        ]
    )
    mo = run(paper)
    assert mo.traffic_light == "info"
    assert mo.summary_text == (
        "0 papers shared both data and code, 1 only data, 0 only code, and 1 neither."
    )
    assert mo.report == mo.summary_text
    assert mo.summary_table["data_open"].tolist() == [False, True]
    assert mo.summary_table["on_request"].tolist() == [False, True]


def test_paperlist_summary_text(psychsci: pc.PaperList, demo: pc.Paper) -> None:
    papers = pc.PaperList([*psychsci, demo])
    mo = run(papers)
    assert mo.traffic_light == "info"
    # U106: the papers without a flagged sentence count as "neither" (metacheck: 0)
    assert mo.summary_text == (
        "1 paper shared both data and code, 0 only data, 0 only code, and 3 neither."
    )
    assert mo.report == mo.summary_text
    # table rows follow the paper order, then text_id
    order = {pid: i for i, pid in enumerate(papers.names)}
    keys = list(zip(mo.table["paper_id"].map(order), mo.table["text_id"], strict=True))
    assert keys == sorted(keys)


def test_duplicate_paper_ids(demo: pc.Paper) -> None:
    # U101: metacheck stops with "factor level [2] is duplicated"; U208: the second paper
    # is renamed, so the list is two papers
    with pytest.warns(PytacheckWarning, match="'to_err_is_human' as 'to_err_is_human~2'"):
        mo = run(pc.PaperList([demo, demo]))
    assert mo.summary_table["paper_id"].tolist() == ["to_err_is_human", "to_err_is_human~2"]
    assert (
        mo.summary_text
        == "2 papers shared both data and code, 0 only data, 0 only code, and 0 neither."
    )


def test_empty_paper_list() -> None:
    # U79: metacheck 0.3's summarise() failed on `text[data]` (its searches of an empty
    # list have no text column); 0.4 answers an empty input with .empty_input_result()
    mo = run(pc.PaperList([]))
    assert mo.traffic_light == "na"
    assert mo.summary_text == "There was no text to check."
    assert len(mo.summary_table) == 0


def test_text_table_without_text_column_errors() -> None:
    # text_search() searches the first column and drops `text`, so the module cannot
    # quote its sentences and fails (metacheck fails too; its message is not checked here)
    prefix = "Running the module 'open_practices' produced errors: "
    p = pc.test_paper(["hello"])
    t = p.text.assign(note="data are available on the osf")
    p.text = t[["note"] + [c for c in t.columns if c not in ("note", "text")]]
    with pytest.raises(ModuleError) as err:
        run(p)
    assert str(err.value) == prefix + "open_practices needs a text table with a `text` column."
    p = pc.test_paper(["data are available on the osf"])
    p.text = p.text.drop(columns="text")
    with pytest.raises(ModuleError) as err:
        run(p)
    assert str(err.value).startswith(prefix)


def test_does_not_mutate_paper(demo: pc.Paper) -> None:
    before = demo.text.copy()
    run(demo)
    pd.testing.assert_frame_equal(demo.text, before)


# review: paper order and chained summary tables -----------------------------


def _paper(texts: list[str], pid: str) -> pc.Paper:
    p = pc.test_paper(texts)
    p.paper_id = pid
    return p


def test_rows_follow_paper_list_order_not_sorted_ids() -> None:
    # R: factor(paper_id, paper_id(paper)) -> the paper list's order, not C/ICU sort order
    papers = pc.PaperList(
        [
            _paper(["The analysis code is available on GitHub (https://github.com/a/b)."], "zeta"),
            _paper(["Nothing to see."], "Alpha"),
            _paper(["Data are archived at https://zenodo.org/1."], "beta"),
            _paper(["Scripts are available at https://github.com/s/t, data on request."], "Beta"),
        ]
    )
    mo = run(papers)
    assert mo.table["paper_id"].tolist() == ["zeta", "beta", "Beta"]
    assert mo.summary_table["paper_id"].tolist() == ["zeta", "Alpha", "beta", "Beta"]
    assert mo.summary_text == (
        "1 paper shared both data and code, 1 only data, 1 only code, and 1 neither."
    )


def test_chained_na_replace_leaves_open_practices_columns() -> None:
    # U77: all_urls' unnamed na_replace (0) applies only to its own summary column;
    # metacheck applied it to every column of the chain, putting the number 0 in
    # open_practices' list columns and turning its logical NA columns numeric
    papers = pc.PaperList(
        [
            _paper(["The data and code are available at https://osf.io/abcde."], "p1"),
            _paper(["Nothing to see here."], "p2"),
            _paper(["Materials are available on request.", "See www.example.com."], "p3"),
        ]
    )
    mo = pc.module_run(run(papers), "all_urls")
    st = mo.summary_table
    data = st["data_statements"].tolist()
    assert data[0] == ["The data and code are available at https://osf.io/abcde."]
    assert pd.isna(data[1]) and pd.isna(data[2])
    assert st["materials_statements"].tolist()[2] == ["Materials are available on request."]
    assert pd.isna(st["prereg_statements"].tolist()[0])
    # open_practices' own na_replace: data_open and code_open are FALSE for p2
    assert st["data_open"].tolist() == [True, False, False]
    # p2 has no flagged sentence: FALSE in every flag (U106), not NA
    assert st["materials_open"].tolist() == [False, False, False]
    assert st["on_request"].tolist() == [False, False, True]
    assert st["urls"].tolist() == [1, 0, 1]


def test_list_column_in_the_text_table() -> None:
    # papers from older bibr exports have a list column (_bbox_2d) in the text table;
    # it is part of the join key, and the module used to stop on the unhashable list
    texts = [
        "The data are available at https://osf.io/abc.",
        "Code is on GitHub: github.com/a/b.",
        "Data and code are available at https://osf.io/abc.",
    ]
    plain = run(pc.test_paper(texts))
    paper = pc.test_paper(texts)
    paper["text"]["_bbox_2d"] = [[1, 2, 3, 4], [5, 6, 7, 8], [9, 10, 11, 12]]
    out = run(paper)
    assert out.traffic_light == plain.traffic_light == "green"
    assert out.summary_text == plain.summary_text
    assert len(out.table) == len(plain.table)


# ---------------------------------------------------------------------------
# D83: bibr's data availability statement
# ---------------------------------------------------------------------------


def _with_statement(sentences: list[str], statement: str) -> pc.Paper:
    paper = pc.test_paper(sentences)
    info = paper["info"].copy()
    info["data_availability"] = pd.array([statement], dtype="string")
    paper["info"] = info
    return paper


def test_statement_sentences_need_no_data_word() -> None:
    paper = _with_statement(
        ["We ran a study."],
        "All data used are publicly available. They can be found at https://osf.io/abc.",
    )
    mo = run(paper)
    # metacheck 0.5.1 (#750): the statement in `info` is read as a whole and sorted into a
    # kind; it is not added to the table of sentences
    assert (mo.traffic_light, mo.summary_text) == ("yellow", "Shared data detected.")
    assert len(mo.table) == 0
    st = mo.summary_table
    assert st["data_statement_kind"].tolist() == ["repository"]
    assert st["data_statement"].tolist() == [
        "All data used are publicly available. They can be found at https://osf.io/abc."
    ]
    assert st["data_open"].tolist() == [True]


def test_statement_in_the_text_is_not_added_twice() -> None:
    paper = _with_statement(
        ["Data are available at https://osf.io/abc."], "Data are available at https://osf.io/abc."
    )
    mo = run(paper)
    assert mo.table["text_id"].tolist() == [1]


def test_statement_naming_code_is_not_a_data_statement() -> None:
    paper = _with_statement(
        ["We ran a study."], "The analysis code can be found at https://github.com/a/b."
    )
    mo = run(paper)
    # the statement is a data availability statement of no known kind; the code it names
    # is not in the text, so no code is found (metacheck 0.5.1)
    assert mo.summary_table["data_open"].tolist() == [False]
    assert mo.summary_table["code_open"].tolist() == [False]
    assert mo.summary_table["data_statement_kind"].tolist() == ["other"]


def test_no_data_to_share() -> None:
    paper = _with_statement(
        ["We review the literature."],
        "Data sharing is not applicable to this article as no new data were created or "
        "analyzed in this study.",
    )
    mo = run(paper)
    # metacheck 0.5.1: the statement's kind is "no_data" and the report quotes it; the light
    # and summary are those of a paper that shared neither
    assert mo.traffic_light == "yellow"
    assert mo.summary_text == "Neither shared data nor code detected."
    assert mo.summary_table["data_statement_kind"].tolist() == ["no_data"]
    assert mo.report[-1] == (
        "The data availability statement says that there are no data to share:\n\n> "
        "Data sharing is not applicable to this article as no new data were created or "
        "analyzed in this study."
    )


def test_no_data_with_shared_code() -> None:
    paper = _with_statement(
        ["The simulation code is available at https://github.com/a/b."],
        "No data were collected for this study.",
    )
    mo = run(paper)
    # metacheck 0.5.1: shared code alone is yellow, also when the paper has no data
    assert mo.traffic_light == "yellow"
    assert mo.summary_text == "Shared code detected."
    assert mo.summary_table["data_statement_kind"].tolist() == ["no_data"]


def test_no_data_counts_in_a_paper_list() -> None:
    papers = pc.PaperList(
        [
            _with_statement(["We review."], "No data were used for the research described."),
            pc.test_paper(["Data are available at https://osf.io/abc."]),
        ]
    )
    mo = run(papers)
    # metacheck 0.5.1: the summary does not count the statements; the table has their kinds
    assert mo.summary_text == (
        "0 papers shared both data and code, 1 only data, 0 only code, and 1 neither."
    )
    assert mo.summary_table["data_statement_kind"].tolist() == ["no_data", "none"]


# -- fixed in pytacheck (U286): data that were "analysed", and accession codes ------------------


@pytest.mark.parametrize(
    "sentence",
    [
        "The datasets generated and/or analysed during the current study are available in the OSF "
        "repository, https://osf.io/abcde.",
        "The datasets used and analyzed during the current study are available at "
        "https://osf.io/abcde.",
        "All data generated or analysed during this study are available at https://osf.io/abcde.",
        "The structure is available in the Protein Data Bank under accession code 9X0E, data at "
        "https://osf.io/abcde.",
    ],
)
def test_analysed_data_and_accession_codes_are_no_code(sentence: str) -> None:
    mo = run(pc.test_paper([sentence]))
    assert mo.summary_table["data_open"].tolist() == [True]
    assert mo.summary_table["code_open"].tolist() == [False]
    assert mo.summary_table["code_sharing"].isna().tolist() == [True]


@pytest.mark.parametrize(
    "sentence",
    [
        "All data and analysis files are available at https://osf.io/abcde.",
        "The analyses are available at https://osf.io/abcde.",
        "The analytic syntax is available at https://osf.io/abcde.",
        "The data were analysed in R, and the scripts are available at https://osf.io/abcde.",
        "Data are available in GEO under accession code GSE1234, and the code is available at "
        "https://github.com/user/repo.",
    ],
)
def test_analysis_files_and_code_beside_an_accession_code_are_code(sentence: str) -> None:
    assert run(pc.test_paper([sentence])).summary_table["code_open"].tolist() == [True]


@pytest.mark.parametrize(
    "sentence",
    [
        "The data and codes used to analyze the data are available at https://github.com/lab/study.",
        "The SPSS syntax used to analyse the data can be found at https://osf.io/abcde.",
        "The Stata do-files used to analyze the data are available at https://osf.io/abcde.",
        "The Jupyter notebooks used to analyze the data are available on GitHub.",
        "Data analytics workflows are available at https://osf.io/abcde.",
        "The open access code for this study is available at https://github.com/lab/study.",
        "The open-access code for this study is available at https://github.com/lab/study.",
        "The diagnostic code (Stan) can be found at https://osf.io/abcde.",
        "The stimulation procedure code is available on GitHub.",
    ],
)
def test_other_names_of_shared_code_are_code(sentence: str) -> None:
    assert run(pc.test_paper([sentence])).summary_table["code_open"].tolist() == [True]


@pytest.mark.parametrize(
    "code",
    [
        "accession code",
        "access code",
        "PDB code",
        "ICD-10 code",
        "diagnosis code",
        "ICD-10 diagnosis codes",
        "diagnostic codes for the patients",
        "postal code",
        "zip code",
        "QR code",
    ],
)
def test_codes_of_databases_and_classifications_are_no_code(code: str) -> None:
    mo = run(pc.test_paper([f"The data and the {code} are available at https://osf.io/abcde."]))
    assert mo.summary_table["data_open"].tolist() == [True]
    assert mo.summary_table["code_open"].tolist() == [False]


def test_analytical_tools_are_no_code() -> None:
    mo = run(pc.test_paper(["Reagents and analytical tools are available on request."]))
    assert mo.summary_table["code_sharing"].isna().tolist() == [True]
