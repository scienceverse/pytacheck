"""Tests for the all_urls module (ports of metacheck's testthat tests).

Sources: tests/testthat/test-module-.R ("all_urls", "chaining modules -
paperlist", "all builtin modules have essential components") and
tests/testthat/test-report.R ("module_report" without validation).
"""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import SECTION_LEVELS, module_find

MODULE = "all_urls"


def test_all_urls_listed() -> None:
    assert MODULE in pc.module_list()["name"].tolist()


def test_all_urls_essential_components() -> None:
    info = pc.module_info(MODULE)
    assert info.title == "List All URLs"
    assert info.description == "List all the URLs in the main text."
    assert info.details.startswith("Lists the links bibr extracted from the document")
    assert info.keywords[0] in SECTION_LEVELS
    assert info.keywords == ("general",)
    assert info.requires == ()


def test_all_urls_demo(demo: pc.Paper) -> None:
    urls = pc.module_run(demo, MODULE)
    assert urls.traffic_light == "info"
    assert "https://osf.io/48ncu" in urls.table["text"].tolist()
    assert urls.module == MODULE
    assert urls.summary_text == f"We found {len(urls.table)} possible URLs."
    assert urls.report != ""
    assert urls.na_replace == 0
    st = urls.summary_table
    assert st.columns.tolist() == ["paper_id", "urls"]
    assert st["urls"].tolist() == [len(urls.table)]


def test_all_urls_iteration(psychsci: pc.PaperList) -> None:
    out = pc.module_run(psychsci, MODULE)
    ids = out.table["paper_id"].unique().tolist()
    assert set(ids) <= set(psychsci.names)
    # every paper gets a row, papers without URLs get 0 (na_replace)
    assert out.summary_table["paper_id"].tolist() == psychsci.names
    assert out.summary_table["urls"].notna().all()
    counts = out.table["paper_id"].value_counts()
    for pid, n in zip(out.summary_table["paper_id"], out.summary_table["urls"], strict=True):
        assert n == counts.get(pid, 0)


def test_all_urls_none() -> None:
    out = pc.module_run(pc.test_paper(["Nothing here.", "Or here."]), MODULE)
    assert out.traffic_light == "na"
    assert len(out.table) == 0
    assert out.summary_table["urls"].tolist() == [0]


def test_all_urls_empty_paper() -> None:
    out = pc.module_run(pc.paper(), MODULE)
    assert out.traffic_light == "na"
    assert len(out.table) == 0
    assert "paper_id" in out.table.columns


def test_all_urls_paperlist() -> None:
    papers = pc.PaperList(
        [
            pc.test_paper(["See https://osf.io/abcde/.", "And https://github.com/x/y."]),
            pc.test_paper(["No links."]),
        ]
    )
    out = pc.module_run(papers, MODULE)
    assert out.traffic_light == "info"
    assert out.summary_table["urls"].tolist() == [2, 0]


def test_chaining_modules_paperlist(psychsci: pc.PaperList) -> None:
    marg = pc.module_run(psychsci, "marginal")
    url = pc.module_run(psychsci, MODULE)
    x = pc.module_run(pc.module_run(psychsci, "marginal"), MODULE)
    assert x.summary_table.columns.tolist() == ["paper_id", "marginal", "urls"]
    pd.testing.assert_series_equal(
        x.summary_table["marginal"], marg.summary_table["marginal"], check_names=False
    )
    pd.testing.assert_series_equal(
        x.summary_table["urls"], url.summary_table["urls"], check_names=False
    )


def test_chaining_with_all_p_values(psychsci: pc.PaperList) -> None:
    try:
        module_find("all_p_values")
    except Exception:
        pytest.skip("all_p_values is not ported yet")
    p = pc.module_run(psychsci, "all_p_values")
    url = pc.module_run(psychsci, MODULE)
    x = pc.module_run(pc.module_run(psychsci, "all_p_values"), MODULE)
    assert x.summary_table.columns.tolist() == ["paper_id", "p_values", "urls"]
    assert x.summary_table["p_values"].tolist() == p.summary_table["p_values"].tolist()
    assert x.summary_table["urls"].tolist() == url.summary_table["urls"].tolist()


def test_module_report_without_validation(demo: pc.Paper) -> None:
    try:
        from metacheck.report.report import module_report
    except ImportError:  # pragma: no cover - ported concurrently
        pytest.skip("module_report is not available")
    rep = module_report(pc.module_run(demo, MODULE))
    assert "::: {.validation}" not in rep


def test_does_not_mutate_paper(demo: pc.Paper) -> None:
    before = demo.text.copy()
    pc.module_run(demo, MODULE)
    pd.testing.assert_frame_equal(demo.text, before)


# bibr's links and the plain-text URLs that are not links (D82) ---------------------------


def _with_links(sentences: list[str], links: list[dict[str, object]]) -> pc.Paper:
    """A test paper whose ``url`` table holds *links* (``text_id`` is 1-based)."""
    paper = pc.test_paper(sentences)
    paper["url"] = pd.DataFrame(
        {
            "url_id": pd.array(range(1, len(links) + 1), dtype="Int64"),
            "href": pd.array([x["href"] for x in links], dtype="string"),
            "link_text": pd.array([x.get("link_text") for x in links], dtype="string"),
            "text_id": pd.array([x["text_id"] for x in links], dtype="Int64"),
            "start": pd.array([x.get("start") for x in links], dtype="Int64"),
            "end": pd.array([x.get("end") for x in links], dtype="Int64"),
        }
    )
    return paper


def test_all_urls_columns(demo: pc.Paper) -> None:
    table = pc.module_run(demo, MODULE).table
    assert table.columns.tolist()[-4:] == ["link_text", "url", "domain", "source"]
    assert set(table["source"]) == {"link"}
    assert table["domain"].tolist()[:2] == ["osf.io", "aspredicted.org"]


def test_all_urls_link_cut_by_a_line_break(demo: pc.Paper) -> None:
    # the TEI's link stops at the line break; the text has the whole URL
    assert "https://github.com/Lak-" in demo["url"]["href"].tolist()
    table = pc.module_run(demo, MODULE).table
    assert "https://github.com/Lak-ens/to_err_is_human" in table["url"].tolist()
    assert "https://github.com/Lak-" not in table["url"].tolist()


def test_all_urls_drops_dotted_names(demo: pc.Paper) -> None:
    assert "pwr.t.test" not in pc.module_run(demo, MODULE).table["text"].tolist()
    paper = pc.test_paper(
        [
            "We used is.na(x), pwr.t.test, data.csv and Soc.Lond in the code.",
            "See osf.io, version 1.9.12.31, http://10.0.0.1/x and doi:10.5555/xyz.abc.",
        ]
    )
    table = pc.module_run(paper, MODULE).table
    assert table["text"].tolist() == ["osf.io", "http://10.0.0.1/x"]
    assert table["url"].tolist() == ["https://osf.io", "http://10.0.0.1/x"]
    assert table["source"].tolist() == ["text", "text"]


def test_all_urls_repairs_text_matches() -> None:
    paper = pc.test_paper(
        ["Notes (https://osf.io/abc).foot_2 and ftp://files.example.net/pub and naïve.org/x."]
    )
    table = pc.module_run(paper, MODULE).table
    assert table["text"].tolist() == [
        "https://osf.io/abc",
        "ftp://files.example.net/pub",
        "naïve.org/x",
    ]


def test_all_urls_link_text() -> None:
    paper = _with_links(
        ["The data are on OSF and at https://osf.io/abc/.", "No link here."],
        [
            {"href": "https://osf.io/xyz", "link_text": "on OSF", "text_id": 1, "start": 13},
            {"href": "https://osf.io/abc/", "text_id": 1, "start": 27},
        ],
    )
    out = pc.module_run(paper, MODULE)
    table = out.table
    assert table["url"].tolist() == ["https://osf.io/xyz", "https://osf.io/abc/"]
    assert table["text"].tolist() == ["https://osf.io/xyz", "https://osf.io/abc"]
    assert table["link_text"].tolist()[0] == "on OSF"
    assert pd.isna(table["link_text"].tolist()[1])
    assert table["source"].tolist() == ["link", "link"]
    assert out.summary_table["urls"].tolist() == [2]


def test_all_urls_links_and_text_in_document_order() -> None:
    paper = _with_links(
        ["First www.example.org/a then the link.", "Mail someone@example.com."],
        [
            {"href": "https://example.com/b", "link_text": "the link", "text_id": 1},
            {"href": "mailto:someone@example.com", "text_id": 2},
            {"href": "http://pss", "text_id": 2},
        ],
    )
    table = pc.module_run(paper, MODULE).table
    # the e-mail link and the cut-off http://pss are left out
    assert table["url"].tolist() == ["https://www.example.org/a", "https://example.com/b"]
    assert table["source"].tolist() == ["text", "link"]


def test_all_urls_bare_host_is_not_a_link_to_a_page_on_it() -> None:
    paper = _with_links(
        ["We preregistered on AsPredicted.org (https://aspredicted.org/abc.pdf)."],
        [{"href": "https://aspredicted.org/abc.pdf", "text_id": 1}],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["text"].tolist() == ["AsPredicted.org", "https://aspredicted.org/abc.pdf"]
    assert table["source"].tolist() == ["text", "link"]


def test_all_urls_local_file_link_stands_for_its_text() -> None:
    paper = _with_links(
        ["Materials: osf .io/6b4ag."],
        [
            {
                "href": "file://localhost/opt/grobid/tmp/osf.io/6b4ag",
                "link_text": "osf .io/6b4ag",
                "text_id": 1,
            }
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist() == ["https://osf.io/6b4ag"]
    assert table["source"].tolist() == ["link"]


def test_all_urls_joins_a_link_cut_before_a_hyphen() -> None:
    # a PDF reader's url table cuts "https://CRAN.R -project.org/package=emmeans" in two
    s = "Emmeans [Computer software]. https://CRAN.R -project.org/package=emmeans Meade, A. W."
    a = s.index("https://CRAN.R")
    b = s.index("-project")
    paper = _with_links(
        [s],
        [
            {"href": "https://CRAN.R", "text_id": 1, "start": a, "end": a + 14},
            {
                "href": "https://-project.org/package=emmeans",
                "text_id": 1,
                "start": b,
                "end": b + 28,
            },
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist() == ["https://CRAN.R-project.org/package=emmeans"]
    assert table["source"].tolist() == ["link"]


def test_all_urls_hyphen_link_far_from_the_link_before_stays() -> None:
    s = "See https://osf.io/abc and later -x.org/y here."
    paper = _with_links(
        [s],
        [
            {"href": "https://osf.io/abc", "text_id": 1, "start": 4, "end": 22},
            {
                "href": "https://-x.org/y",
                "text_id": 1,
                "start": s.index("-x"),
                "end": s.index(" here"),
            },
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist()[0] == "https://osf.io/abc"
    assert len(table) == 2


def test_all_urls_link_with_text_glued_after_a_bracket_is_one_link() -> None:
    s = "We preregistered on AsPredicted.org (https://aspredicted.org/i9vw6.pdf).2"
    at = s.index("https://")
    paper = _with_links(
        [s],
        [
            {
                "href": "https://aspredicted.org/i9vw6.pdf",
                "text_id": 1,
                "start": at,
                "end": at + 33,
            },
            {
                "href": "https://aspredicted.org/i9vw6.pdf).2",
                "text_id": 1,
                "start": at,
                "end": at + 36,
            },
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["text"].tolist() == ["AsPredicted.org", "https://aspredicted.org/i9vw6.pdf"]


def test_all_urls_keeps_table_cell_links() -> None:
    paper = pc.test_paper(["See Table 1 for the datasets."])
    paper["section"] = pd.DataFrame(
        {
            "section_id": pd.array([1], dtype="Int64"),
            "header": pd.array(["Methods"], dtype="string"),
            "section_type": pd.array(["method"], dtype="string"),
        }
    )
    paper["table"] = pd.DataFrame(
        {
            "table_id": pd.array([1], dtype="Int64"),
            "label": pd.array(["Table 1"], dtype="string"),
            "section_id": pd.array([1], dtype="Int64"),
            "page_number": pd.array([3], dtype="Int64"),
        }
    )
    paper["url"] = pd.DataFrame(
        {
            "url_id": pd.array([1], dtype="Int64"),
            "href": pd.array(["https://osf.io/tbl99/"], dtype="string"),
            "link_text": pd.array(["OSF Table Link"], dtype="string"),
            "text_id": pd.array([pd.NA], dtype="Int64"),
            "table_id": pd.array([1], dtype="Int64"),
            "start": pd.array([pd.NA], dtype="Int64"),
            "end": pd.array([pd.NA], dtype="Int64"),
        }
    )
    out = pc.module_run(paper, MODULE)
    assert out.traffic_light == "info"
    assert out.summary_table["urls"].tolist() == [1]
    assert out.table["url"].tolist() == ["https://osf.io/tbl99/"]
    assert out.table["domain"].tolist() == ["osf.io"]
    assert out.table["link_text"].tolist() == ["OSF Table Link"]
    assert out.table["source"].tolist() == ["link"]
    assert out.table["header"].tolist() == ["Methods"]
    assert out.table["section_type"].tolist() == ["method"]
    assert pd.isna(out.table["text_id"].iloc[0])


def test_all_urls_gives_a_link_in_a_cell_the_row_that_prints_it() -> None:
    def run(cell: str) -> pd.DataFrame:
        paper = pc.test_paper(["Results.", "Table 1. Repositories."])
        paper["table"] = pd.DataFrame(
            {
                "table_id": pd.array([1], dtype="Int64"),
                "text_id": pd.array([2], dtype="Int64"),
                "caption": pd.array(["Repositories."], dtype="string"),
                "contents": pd.Series([[["Repo", "Link"], ["OSF", cell]]], dtype=object),
            }
        )
        paper["url"] = pd.DataFrame(
            {
                "url_id": pd.array([1], dtype="Int64"),
                "href": pd.array(["https://osf.io/xyz99"], dtype="string"),
                "link_text": pd.array(["OSF data"], dtype="string"),
                "text_id": pd.array([pd.NA], dtype="Int64"),
                "table_id": pd.array([1], dtype="Int64"),
                "start": pd.array([pd.NA], dtype="Int64"),
                "end": pd.array([pd.NA], dtype="Int64"),
            }
        )
        return pc.module_run(paper, MODULE).table

    # listed once, at the row and not at the caption
    (row,) = run("https://osf.io/xyz99").to_dict("records")
    assert (row["text_id"], row["table_id"], row["place"]) == (1_000_010_001, 1, "table_cell")
    assert (row["source"], row["link_text"]) == ("link", "OSF data")
    # a link whose URL is not written in a cell has no place in the text (R: its caption)
    (row,) = run("data").to_dict("records")
    assert row["url"] == "https://osf.io/xyz99"
    assert pd.isna(row["text_id"])


def test_all_urls_without_bibr_s_links() -> None:
    paper = pc.test_paper(["See osf.io/abcde and our data."])
    paper["url"] = pd.DataFrame(
        {
            "href": pd.array(["https://zenodo.org/records/1"], dtype="string"),
            "link_text": pd.array(["data"], dtype="string"),
            "text_id": pd.array([1], dtype="Int64"),
        }
    )
    assert len(pc.module_run(paper, MODULE).table) == 2
    table = pc.module_run(paper, MODULE, use_bibr=False).table
    assert table["text"].tolist() == ["osf.io/abcde"]


def test_all_urls_ignores_tld_comments_and_split_email_addresses() -> None:
    paper = pc.test_paper(
        [
            "We grew A.under controlled conditions.",
            "Mail team @ institute.org or see osf.io.",
            "Contact author@science. ac.uk.",
            "Contact author@lab.сom.ua.",  # Cyrillic letter in a broken email
            "Smith et.al measured 34 mol.kg-1.",
            "The files included run.py and filter_reads.pl.",
            "fit.co <- model$new()",
        ]
    )
    assert pc.module_run(paper, MODULE).table["url"].tolist() == ["https://osf.io"]


def test_doi_suffix_and_independent_domain_in_the_same_sentence() -> None:
    paper = _with_links(
        [
            "The DOI 10.4321/ABC.XYZ/1234 and ABC.XYZ/1234 are distinct.",
            "A second deposited dataset.",
            "Email the researcher.",
            "See https://example.net/data.",
            "Printed literally as https://10.4321/record.14.",
        ],
        [
            {"text_id": 1, "href": "http://10.4321/ABC.XYZ/1234", "start": 8},
            {"text_id": 2, "href": "10.4321/record.13"},
            {"text_id": 3, "href": "https://researcher@example.org"},
            {"text_id": 4, "href": "https://doi.org/https://example.net/data"},
            {"text_id": 5, "href": "https://10.4321/record.14"},
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist() == [
        "https://doi.org/10.4321/ABC.XYZ/1234",
        "https://ABC.XYZ/1234",
        "https://doi.org/10.4321/record.13",
        "https://example.net/data",
        "https://10.4321/record.14",
    ]
    assert table["source"].tolist() == ["link", "text", "link", "link", "link"]


@pytest.mark.parametrize("both_linked", [True, False])
def test_record_and_file_in_one_sentence_are_separate_links(both_linked: bool) -> None:
    record = "https://example.org/records/123"
    archive = record + "/files/research.zip"
    sentence = f"Record {record} and archive {archive}."
    paper = _with_links(
        [sentence],
        [
            {"href": target, "start": sentence.index(target), "text_id": 1}
            for target in ([record, archive] if both_linked else [record])
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist() == [record, archive]
    assert table["source"].tolist() == ["link", "link" if both_linked else "text"]


@pytest.mark.parametrize("with_end", [True, False])
def test_linked_label_and_subsequent_printed_url_are_distinct(with_end: bool) -> None:
    record = "https://example.org/study/23"
    archive = record + "/file.zip"
    paper = _with_links(
        [f"Use here {archive}.", "Download at example.org and see example.org again."],
        [
            {
                "href": record,
                "start": 4,
                "end": 8 if with_end else None,
                "text_id": 1,
                "link_text": "here",
            },
            {
                "href": record,
                "start": 12,
                "end": 23 if with_end else None,
                "text_id": 2,
                "link_text": "example.org",
            },
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist() == [record, archive, record, "https://example.org"]
    assert table["source"].tolist() == ["link", "text", "link", "text"]


def test_dotted_initials_degrees_units_and_filenames() -> None:
    paper = pc.test_paper(
        [
            "The B.Sc. students measured 40N.cm and 1 ml.kg.-1.",
            "A.T., J.Ma and R.D. did the analysis.",
            "Data S2: raw.zip.",
            "The command compute.sh failed with p..gy.",
            "See 3exp.it, X.AI, https://raw.zip and https://10.0.0.1/x.",
        ]
    )
    assert pc.module_run(paper, MODULE).table["url"].tolist() == [
        "https://3exp.it",
        "https://X.AI",
        "https://raw.zip",
        "https://10.0.0.1/x",
    ]


def test_all_urls_preserves_explicit_links_and_joins_wrapped_domains() -> None:
    paper = pc.test_paper(
        [
            "1www.example.org.Copyright 2025.",
            "Contact the repository at https://exa\u200b mple.net/data.",
            "See doi:https://doi.org/10.4321/abc\u200b-x.",
            "Code at https://example.py/ or https://example.net/run_it.py.",
            "The online survey is at example.pl.",
        ]
    )
    assert pc.module_run(paper, MODULE).table["url"].tolist() == [
        "https://www.example.org",
        "https://example.net/data",
        "https://doi.org/10.4321/abc-x",
        "https://example.py",
        "https://example.net/run_it.py",
        "https://example.pl",
    ]


def test_all_urls_distinguishes_publication_notices_from_research_links() -> None:
    doi = "10.1234/Article"
    url = f"https://doi.org/{doi}"
    licence = "https://creativecommons.org/licenses/by/4.0"
    paper = _with_links(
        [
            f"To view a copy of this licence see {licence}.",
            f"Licence information for the archived data is at {licence}.",
            f"{url}.",
            f"{url}.g001",
            f"{url}.s001",
            f"Reanalysed the experiment from {url}.",
            "The main text links to the figure.",
            f"{url}2.g001",
        ],
        [
            {"text_id": 1, "href": licence, "link_text": licence},
            {"text_id": 7, "href": url + ".g001", "link_text": "the figure"},
        ],
    )
    paper.info["doi"] = doi.lower()
    assert pc.module_run(paper, MODULE).table["text_id"].tolist() == list(range(1, 9))
    table = pc.module_run(paper, MODULE, scope="article").table
    assert table["text_id"].tolist() == [2, 5, 6, 7, 8]
    assert table["url"].tolist() == [licence, url + ".s001", url, url + ".g001", url + "2.g001"]


def test_article_scope_omits_publication_history_and_keeps_study_materials() -> None:
    doi = "10.4321/Study"
    url = "https://doi.org/" + doi
    paper = _with_links(
        [
            f"Citation: A. Researcher, Journal (2025) {url}.",
            f"The editorial history of this paper is at {url}.",
            f"Reviewed preprint v2, author response {url}.2.report1.",
            "Preprint posted 10 March 2025.",
            f"See supplementary material in the version of record {url}.s001.",
            f"See a different version of record {url}9.1.",
            f"Data supporting this paper are at {url}.",
            "Article reuse guidelines: example.org/journals-permissions",
        ],
        [
            {"text_id": 4, "href": "https://doi.org/10.4321/pre", "link_text": "10 March 2025"},
            {
                "text_id": 8,
                "href": "https://example.org/journals-permissions",
                "link_text": "example.org/journals-permissions",
            },
        ],
    )
    paper["info"]["doi"] = doi
    assert pc.module_run(paper, MODULE).table["text_id"].tolist() == list(range(1, 9))
    out = pc.module_run(paper, MODULE, scope="article").table
    assert out["text_id"].tolist() == [5, 6, 7]


def test_article_scope_omits_editorial_profiles_only_in_a_credit_line() -> None:
    profile = "https://example.org/people/456"
    report = "https://example.org/report/456"
    paper = _with_links(
        ["Reviewed by: A. Editor, see report.", "We sampled profiles such as A. Editor."],
        [
            {"text_id": 1, "href": profile, "link_text": "A. Editor"},
            {"text_id": 1, "href": report, "link_text": "report"},
            {"text_id": 2, "href": profile, "link_text": "A. Editor"},
        ],
    )
    assert pc.module_run(paper, MODULE).table["url"].tolist() == [profile, report, profile]
    urls = pc.module_run(paper, MODULE, scope="article").table["url"].tolist()
    assert urls == [report, profile]


def test_article_scope_distinguishes_author_profiles_from_orcid_studies() -> None:
    url = "https://orcid.org/0000-0001-2345-678X"
    authors = pc.test_paper([f"A. Researcher {url}"])
    authors.section["header"] = "ORCID iDs"
    assert pc.module_run(authors, MODULE).table["url"].tolist() == [url]
    assert pc.module_run(authors, MODULE, scope="article").table.empty
    methods = pc.test_paper([f"We verified profiles such as {url}."])
    assert pc.module_run(methods, MODULE, scope="article").table["url"].tolist() == [url]


def test_all_urls_optional_furniture_requires_explicit_location() -> None:
    paper = _with_links(
        ["No links in this sentence."],
        [
            {"text_id": None, "href": "https://example.org/page"},
            {"text_id": None, "href": "https://example.org/ref"},
            {"text_id": None, "href": "https://example.org/unknown"},
            {"text_id": None, "href": "mailto:editor@example.org"},
        ],
    )
    paper.url["where"] = pd.array(["furniture", "references", None, "furniture"], dtype="string")
    assert pc.module_run(paper, MODULE).table.empty
    out = pc.module_run(paper, MODULE, scope="with_furniture")
    assert out.table["url"].tolist() == ["https://example.org/page"]
    assert out.table["section_type"].tolist() == ["furniture"]
    assert pd.isna(out.table["text_id"].iloc[0])
    assert out.summary_table["urls"].tolist() == [1]
    with pytest.raises(pc.ModuleError, match="scope"):
        pc.module_run(paper, MODULE, scope="unknown")


def test_all_urls_explicit_destinations_override_url_labels() -> None:
    paper = _with_links(
        ["Code at https://example.org/cut.", "The datasets are here."],
        [
            {
                "text_id": 1,
                "href": "https://example.net/full",
                "link_text": "https://example.org/cut",
            },
            {"text_id": 2, "href": "www.example.org/data", "link_text": "here"},
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist() == ["https://example.net/full", "https://www.example.org/data"]
    assert table["link_text"].tolist() == ["https://example.org/cut", "here"]
    assert table["source"].tolist() == ["link", "link"]


def test_all_urls_unicode_hyphen_domain_and_doi_dedup() -> None:
    paper = _with_links(
        [
            "Lamps (natur\u2010nah.de) and doi:10.5281/zenodo.123.",
        ],
        [
            {"text_id": 1, "href": "https://doi.org/10.5281/zenodo.123"},
        ],
    )
    table = pc.module_run(paper, MODULE).table
    assert table["url"].tolist() == ["https://natur-nah.de", "https://doi.org/10.5281/zenodo.123"]
    assert table["domain"].tolist() == ["natur-nah.de", "doi.org"]


def test_all_urls_keeps_printed_path_beside_labelled_homepage_link() -> None:
    paper = _with_links(
        ["The data are on the Open Science Framework: https://osf.io/abcde."],
        [{"text_id": 1, "href": "https://osf.io/", "link_text": "Open Science Framework"}],
    )
    assert set(pc.module_run(paper, MODULE).table["url"].tolist()) == {
        "https://osf.io/",
        "https://osf.io/abcde",
    }
