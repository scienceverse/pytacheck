"""Port of the metacheck 0.5 additions to tests/testthat/test-module-open-practices.R."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.modules import open_practices as OP
from tests.httpmock import UPSTREAM_TESTS

FMT = UPSTREAM_TESTS / "fixtures" / "formats"
ADVICE = (
    "Data available upon request is too often not available after some years have passed. "
    "Upload the data to a repository, under restriction if need be, so that files are stored "
    "and in principle accessible in the future."
)


def run(p):
    return pc.module_run(p, "open_practices")


def has(mo, text: str) -> bool:
    report = mo["report"]
    items = [report] if isinstance(report, str) else list(report or [])
    return any(isinstance(x, str) and text in x for x in items)


def own(text, doi: str | None = "10.1080/02640414.2025.2478731"):
    p = pc.test_paper([text] if isinstance(text, str) else list(text))
    info = p.info.copy()
    info["doi"] = pd.array([doi], dtype="string")
    p.info = info
    return run(p)


def test_printed_addresses_are_locations_only_in_sharing_statements() -> None:
    statements = [
        "Supplementary data can be found online at doi:10.1000/paper.",
        "Study data can be accessed via the study site (www.example.org/data).",
        "Our experiment was preregistered on www.AsPredicted.org.",
        "The online questionnaire used a web survey host (www.example.org).",
        "Smith AB. Analysis of online data access. J Methods. doi:10.1000/article.",
        "Figure 2. Distribution of shared data. Full-size DOI: 10.1000/paper/fig-2.",
        "Data analysis in daily life. Available online at doi:10.1000/paper.",
    ]
    mo = own(statements, "10.1000/paper")
    assert mo.table["text"].tolist() == statements[:3]
    assert mo.table["sharing"].iloc[0] == "supplement"
    assert mo.table["prereg"].tolist() == [False, False, True]
    assert not mo.summary_table["data_open"].iloc[0]


def statement_paper(text):
    p = pc.test_paper([text] if isinstance(text, str) else list(text))
    se = p.section.copy()
    se["section_type"] = "data_availability"
    se["header"] = "Data availability statement"
    p.section = se
    return p


def kind_of(text) -> str:
    return run(statement_paper(text)).summary_table["data_statement_kind"].iloc[0]


def test_the_badges_a_publishers_xml_declares() -> None:
    mo = run(pc.read(FMT / "jats_cases.xml"))
    st = mo.summary_table
    assert st["badge_data"].iloc[0] is True or bool(st["badge_data"].iloc[0])
    assert not st["badge_materials"].iloc[0]
    assert not st["badge_prereg"].iloc[0]
    assert has(mo, "open-science badge Open Data")
    mo = run(pc.demopaper())
    assert pd.isna(mo.summary_table["badge_data"].iloc[0])
    assert not has(mo, "badge")


def test_a_badge_wins_over_a_search_that_finds_nothing() -> None:
    jats = pc.read(FMT / "jats_cases.xml")
    st = run(jats).summary_table
    assert bool(st["data_open"].iloc[0])
    assert st["data_source"].iloc[0] == "both"
    se = jats.section.copy()
    statement = (se["section_type"] == "data_availability").fillna(False)
    se.loc[statement, "header"] = "Notes"
    se.loc[statement, "section_type"] = "appendix"
    jats.section = se
    info = jats.info.copy()
    info["data_availability"] = pd.array([None], dtype="string")
    if "open_practices_statement" in info.columns:
        info["open_practices_statement"] = pd.array([None], dtype="string")
    jats.info = info
    mo = run(jats)
    st = mo.summary_table
    assert bool(st["data_open"].iloc[0])
    assert st["data_source"].iloc[0] == "metadata"
    assert pd.isna(st["materials_source"].iloc[0])
    assert has(mo, "according to the Open Data badge")
    st = run(pc.test_paper(["All data are available at https://osf.io/abcde."])).summary_table
    assert bool(st["data_open"].iloc[0])
    assert st["data_source"].iloc[0] == "text"


def test_the_licence_and_author_contributions() -> None:
    st = run(pc.read(FMT / "jats_cases.xml")).summary_table
    assert st["license"].iloc[0] == "CC BY 4.0"
    assert bool(st["license_open"].iloc[0])
    assert bool(st["contributions"].iloc[0])
    assert bool(st["contributions_credit"].iloc[0])
    assert st["contributions_source"].iloc[0] == "both"
    st = run(pc.read(FMT / "europepmc_cases.xml")).summary_table
    assert st["license"].iloc[0] == "CC BY 4.0"
    st = run(pc.read(FMT / "wiley_cases.xml")).summary_table
    assert st["contributions_source"].iloc[0] == "text"
    assert not st["contributions_credit"].iloc[0]
    st = run(pc.test_paper(["We ran a study."])).summary_table
    assert pd.isna(st["license_open"].iloc[0])
    assert not st["contributions"].iloc[0]


def test_article_license_and_the_credit_role_names() -> None:
    def lic(u):
        return OP._article_license(pc.Paper(info=pd.DataFrame({"license_url": [u]})))

    assert lic("https://creativecommons.org/licenses/by-nc-nd/4.0/")["name"] == "CC BY-NC-ND 4.0"
    assert lic("http://creativecommons.org/publicdomain/zero/1.0/")["name"] == "CC0 1.0"
    assert lic("https://creativecommons.org/licenses/by/3.0/igo/")["open"] is True
    assert lic("http://onlinelibrary.wiley.com/termsAndConditions#vor")["open"] is False
    assert lic(None)["open"] is None
    p = pc.test_paper(["A.B.: Conceptualization, Methodology.", "C.D.: Writing - original draft."])
    se = p.section.copy()
    se["header"] = "Author contributions"
    p.section = se
    assert OP._contributions_declared(p)["credit"]
    p = pc.test_paper(["A.B. designed the study and C.D. wrote the paper."])
    p.section = se
    con = OP._contributions_declared(p)
    assert con["text"]
    assert not con["credit"]


def _paper(text: str, pid: str, article_type: str | None = None):
    p = pc.test_paper([text])
    p.paper_id = pid
    if article_type:
        info = p.info.copy()
        info["article_type"] = pd.array([article_type], dtype="string")
        p.info = info
    return p


def test_the_notice_rule_holds_for_each_paper_of_a_list() -> None:
    mo = run(
        pc.PaperList(
            [
                _paper("Table 1 was wrong.", "n1", "correction"),
                _paper("All data are available at https://osf.io/abcde.", "a1"),
                _paper("We report r(68) = .58.", "a2"),
            ]
        )
    )
    assert mo.traffic_light == "info"
    assert "1 only data, 0 only code, and 1 neither." in mo.summary_text
    assert "Not counted: 1 notice about another article" in mo.summary_text
    mo = run(
        pc.PaperList(
            [
                _paper("Table 1 was wrong.", "n1", "correction"),
                _paper("Table 2 was wrong.", "n2", "correction"),
            ]
        )
    )
    assert mo.traffic_light == "na"


def test_a_link_to_the_article_itself_is_no_repository() -> None:
    mo = own(
        "Supplemental data for this article can be accessed online at "
        "https://doi.org/10.1080/02640414.2025.2478731."
    )
    st = mo.summary_table
    assert not st["data_open"].iloc[0]
    assert mo.table["sharing"].tolist() == ["supplement"]
    assert st["data_sharing"].iloc[0] == "supplement"
    assert pd.isna(st["supplement_data_file"].iloc[0])
    assert has(mo, "points to its own supplement")
    for s in (
        "Supplemental data for this article is available online at: "
        "http://journals.sagepub.com/doi/suppl/10.1371/JOURNAL.PBIO.3001234",
        "The online version contains supplementary data available at "
        "https://doi.org/10.1371/journal.pbio.3001234.",
    ):
        assert not own(s, "10.1371/journal.pbio.3001234").summary_table["data_open"].iloc[0], s
    assert own("Data are available at https://osf.io/abcde.").summary_table["data_open"].iloc[0]
    mo = own(
        "Data can be accessed at https://doi.org/10.1080/02640414.2025.2478731 and at "
        "https://zenodo.org/records/1."
    )
    assert mo.summary_table["data_sharing"].iloc[0] == "repository"
    assert (
        own("Data are available at https://doi.org/10.5281/zenodo.8394958.")
        .summary_table["data_open"]
        .iloc[0]
    )
    assert (
        not own("Supplemental data can be accessed online at https://doi.org/10.1080/x.", doi=None)
        .summary_table["data_open"]
        .iloc[0]
    )
    assert (
        not own("Requests for access to the data can be made at http://www.nhls.ac.za/.")
        .summary_table["data_open"]
        .iloc[0]
    )


def test_data_only_on_request_is_red() -> None:
    for s in (
        "The data are available from the corresponding author upon reasonable request.",
        "Data are available on a reasonable request.",
        "The data are available on the reasonable request of the reader.",
    ):
        mo = run(pc.test_paper([s]))
        assert mo.traffic_light == "red", s
        assert mo.summary_table["data_sharing"].iloc[0] == "on_request", s
        assert has(mo, ADVICE), s
    mo = run(pc.test_paper(["Data are available at https://osf.io/hk4yq/; raw data on request."]))
    assert mo.summary_table["data_sharing"].iloc[0] == "repository"
    assert mo.traffic_light != "red"
    assert not has(mo, ADVICE)
    mo = run(pc.test_paper(["The questionnaires are available on request."]))
    assert mo.traffic_light != "red"
    assert pd.isna(mo.summary_table["data_sharing"].iloc[0])
    mo = run(
        pc.test_paper(
            ["Individual data are not available on request due to the ethics agreement term."]
        )
    )
    assert not mo.summary_table["on_request"].iloc[0]
    assert mo.traffic_light != "red"


def test_a_repository_by_its_doi_and_a_numbered_data_file() -> None:
    def own2(text):
        return own(text, "10.1371/journal.pbio.3001234")

    mo = own2("The underlying data can be found at doi:10.5061/dryad.qd4vd71.")
    assert mo.summary_table["data_open"].iloc[0]
    assert mo.table["sharing"].tolist() == ["repository"]
    for s in (
        "The data underlying this figure can be found in S1 Data. "
        "https://doi.org/10.1371/journal.pbio.3001234.g003",
        "The data underlying this figure can be found in S1 Data.",
    ):
        st = own2(s).summary_table
        assert st["data_open"].iloc[0], s
        assert st["data_sharing"].iloc[0] == "supplement_data", s
    mo = own2(
        [
            "The data underlying Fig 1 can be found in S1 Data.",
            "Other data are available on request.",
        ]
    )
    assert mo.summary_table["data_sharing"].iloc[0] == "supplement_data"
    assert mo.traffic_light != "red"
    assert (
        not own2(
            "The analysis used the lme4 package, available at CRAN.R-project.org/package=lme4."
        )
        .summary_table["code_open"]
        .iloc[0]
    )


KINDS = {
    "not_shared": [
        "Research data are not shared.",
        "The research data from this study is not publicly available.",
        "Individual data are not available on request due to the ethics agreement term.",
        "Due to commercial restrictions, supporting data is not available.",
        "No additional data are available.",
    ],
    "third_party": [
        "The data that support the findings of this study are available from Statsbomb.",
        "Restrictions apply to the availability of this data, which were used under licence for this study.",
        "Data used are property of the Ministry of Health, sourced from the online system.",
    ],
    "supplement": [
        "All data generated or analysed during this study are included in this published article.",
        "All data are presented in the manuscript.",
        "All relevant data are within the paper and its Supporting Information files.",
    ],
    "on_request": [
        "The data that support the findings of this study are available from the corresponding author upon reasonable request.",
        "The data are not publicly available due to privacy restrictions, but are available from the corresponding author on reasonable request.",
        "The original data can be obtained by contacting the first author.",
    ],
    "repository": [
        "The data that support the findings of this study are openly available in Zenodo at 10.5281/zenodo.8394958.",
        "Stimulus material and data are available in the following link: https://osf.io/nrfs4",
        "The raw dataset can be retrieved from https://figshare.com/s/818c1a38da814b0bdf20.",
    ],
    "later": ["The data will be made publicly available after acceptance of the manuscript."],
    "no_data": [
        "Data sharing is not applicable to this article as no new data were created or analyzed in this study.",
        "No data sets were used in this article.",
    ],
    "other": [
        "The study was approved by the local committee.",
        "Requests for the specific purpose of replicating results in this manuscript are welcome.",
    ],
}


@pytest.mark.parametrize(("kind", "sentence"), [(k, s) for k, ss in KINDS.items() for s in ss])
def test_the_data_availability_statement_is_sorted_into_a_kind(kind: str, sentence: str) -> None:
    assert kind_of(sentence) == kind


def test_the_data_availability_statement() -> None:
    assert (
        kind_of(
            [
                "All data is available on request.",
                "Code is available at the following site: https://github.com/someone/some_paper.",
            ]
        )
        == "on_request"
    )
    st = run(pc.test_paper(["We ran a study."])).summary_table
    assert st["data_statement_kind"].iloc[0] == "none"
    assert pd.isna(st["data_statement"].iloc[0])
    mo = run(statement_paper("The research data from this study is not publicly available."))
    assert not mo.summary_table["data_statement_reason"].iloc[0]
    assert mo.traffic_light != "red"
    assert has(mo, "without giving a reason")
    mo = run(statement_paper("Due to commercial restrictions, supporting data is not available."))
    assert mo.summary_table["data_statement_reason"].iloc[0]
    assert has(mo, "and gives a reason")
    assert (
        run(
            statement_paper("Data are available from the authors upon reasonable request.")
        ).traffic_light
        == "red"
    )
    mo = run(
        pc.test_paper(
            [
                "We used two datasets (GSE25099, GSE139869) from the GEO database, which are publicly available."
            ]
        )
    )
    assert not mo.summary_table["data_open"].iloc[0]
    assert mo.table["sharing"].tolist() == ["third_party"]


def test_a_listed_supplement_and_its_file_types() -> None:
    def paper(text: str, file_name: str):
        p = pc.test_paper([text])
        info = p.info.copy()
        info["doi"] = pd.array(["10.1234/abc.1"], dtype="string")
        p.info = info
        url = f"https://publisher.example/suppl/{file_name}"
        p["supplement"] = pd.DataFrame(
            {
                "supplement_id": pd.array([1], dtype="Int64"),
                "label": ["S1"],
                "text_id": pd.array([None], dtype="Int64"),
                "caption": pd.array([None], dtype="string"),
                "doi": pd.array([None], dtype="string"),
                "url": [url],
                "file_name": [file_name],
                "media_type": pd.array([None], dtype="string"),
            }
        )
        return p

    mo = run(
        paper(
            "The raw data are available online at https://publisher.example/suppl/data.xlsx.",
            "data.xlsx",
        )
    )
    st = mo.summary_table
    assert st["supplement_data_file"].iloc[0]
    assert st["data_open"].iloc[0]
    assert st["data_sharing"].iloc[0] == "supplement_data"
    assert has(mo, "data.xlsx")
    mo = run(
        paper(
            "The raw data are available online at https://publisher.example/suppl/tables.docx.",
            "tables.docx",
        )
    )
    st = mo.summary_table
    assert not st["supplement_data_file"].iloc[0]
    assert not st["data_open"].iloc[0]
    assert st["data_sharing"].iloc[0] == "supplement"
    assert has(mo, "which holds no data file")
    p = paper(
        "The data are available from the authors on request; see also https://publisher.example/suppl/tables.docx.",
        "data.xlsx",
    )
    mo = run(p)
    assert mo.summary_table["data_sharing"].iloc[0] == "on_request"
    assert mo.traffic_light == "red"


def test_an_accession_number_and_source_data() -> None:
    mo = own(
        "The data underlying this figure can be found at GEO under accession number GSE153232. "
        "https://doi.org/10.1371/journal.pbio.3001234.g004",
        "10.1371/journal.pbio.3001234",
    )
    assert mo.summary_table["data_open"].iloc[0]
    assert mo.summary_table["data_sharing"].iloc[0] == "repository"
    mo = own(
        "DOI: https://doi.org/10.1371/journal.pbio.3001234.007 The following source data is "
        "available for figure 3: Source data 1.",
        "10.1371/journal.pbio.3001234",
    )
    assert mo.summary_table["data_sharing"].iloc[0] == "supplement_data"
    for s in (
        "Supplemental data for this article can be accessed online at https://doi.org/10.1371/journal.pbio.3001234.",
        "These figures contain a base map and data from OpenStreetMap, which is made available under "
        "the Open Database License. https://doi.org/10.1371/journal.pbio.3001234.g009",
    ):
        assert not own(s, "10.1371/journal.pbio.3001234").summary_table["data_open"].iloc[0], s


def test_the_statement_decides_against_a_request_elsewhere() -> None:
    p = pc.test_paper(
        ["Companies are required to share this data on request.", "Research data are not shared."]
    )
    p.section = pd.DataFrame(
        {
            "section_id": pd.array([1, 2], dtype="Int64"),
            "header": ["Discussion", "Data availability"],
            "section_type": ["discussion", "data_availability"],
        }
    )
    tx = p.text.copy()
    tx["section_id"] = pd.array([1, 2], dtype="Int64")
    p.text = tx
    mo = run(p)
    assert mo.summary_table["data_statement_kind"].iloc[0] == "not_shared"
    assert mo.traffic_light != "red"
    assert (
        run(
            pc.test_paper(
                [
                    "The sequencing data were deposited in GEO and are available under accession number GSE218156."
                ]
            )
        )
        .summary_table["data_open"]
        .iloc[0]
    )


def test_supplement_repository_links_not_stripped_and_detected() -> None:
    # Zenodo link in data_availability ALSO listed in supplement[].url/doi must NOT be stripped
    p = pc.test_paper(["We ran a study."])
    info = p.info.copy()
    info["doi"] = pd.array(["10.1234/article.2026.1"], dtype="string")
    info["data_availability"] = pd.array(
        ["All data are available at https://zenodo.org/records/999."], dtype="string"
    )
    p.info = info
    p["supplement"] = pd.DataFrame(
        {
            "supplement_id": pd.array([1], dtype="Int64"),
            "label": pd.array(["S1"], dtype="string"),
            "text_id": pd.array([pd.NA], dtype="Int64"),
            "caption": pd.array([pd.NA], dtype="string"),
            "doi": pd.array(["10.5281/zenodo.999"], dtype="string"),
            "url": pd.array(["https://zenodo.org/records/999"], dtype="string"),
            "file_name": pd.array(["README.pdf"], dtype="string"),
            "media_type": pd.array(["application/pdf"], dtype="string"),
        }
    )
    mo = run(p)
    assert mo.summary_table["data_statement_kind"].iloc[0] == "repository"
    assert bool(mo.summary_table["data_open"].iloc[0])

    # A non-data PDF appendix hosted on Figshare in supplement[] does NOT trigger data_open on its own
    p_doc = pc.test_paper(["We ran a study."])
    info_doc = p_doc.info.copy()
    info_doc["doi"] = pd.array(["10.1234/article.2026.2"], dtype="string")
    p_doc.info = info_doc
    p_doc["supplement"] = pd.DataFrame(
        {
            "supplement_id": pd.array([1], dtype="Int64"),
            "label": pd.array(["S1 Appendix"], dtype="string"),
            "text_id": pd.array([pd.NA], dtype="Int64"),
            "caption": pd.array(["Supplementary tables."], dtype="string"),
            "doi": pd.array(["10.6084/m9.figshare.12345"], dtype="string"),
            "url": pd.array(["https://figshare.com/articles/dataset/12345"], dtype="string"),
            "file_name": pd.array(["S1_Appendix.pdf"], dtype="string"),
            "media_type": pd.array(["application/pdf"], dtype="string"),
        }
    )
    assert not bool(run(p_doc).summary_table["data_open"].iloc[0])

    # An explicit on_request statement is NOT overridden by supplement[].url
    p_req = pc.test_paper(["We ran a study."])
    info_req = p_req.info.copy()
    info_req["doi"] = pd.array(["10.1234/article.2026.3"], dtype="string")
    info_req["data_availability"] = pd.array(
        ["Data are available from the corresponding author on reasonable request."],
        dtype="string",
    )
    p_req.info = info_req
    p_req["supplement"] = pd.DataFrame(
        {
            "supplement_id": pd.array([1], dtype="Int64"),
            "label": pd.array(["Supplementary Data 1"], dtype="string"),
            "text_id": pd.array([pd.NA], dtype="Int64"),
            "caption": pd.array([pd.NA], dtype="string"),
            "doi": pd.array(["10.17605/osf.io/abcde"], dtype="string"),
            "url": pd.array(["https://osf.io/abcde"], dtype="string"),
            "file_name": pd.array(["data.csv"], dtype="string"),
            "media_type": pd.array(["text/csv"], dtype="string"),
        }
    )
    mo_req = run(p_req)
    assert mo_req.summary_table["data_statement_kind"].iloc[0] == "on_request"
    assert not bool(mo_req.summary_table["data_open"].iloc[0])
    assert mo_req.traffic_light == "red"
