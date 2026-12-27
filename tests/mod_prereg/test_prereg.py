"""Port of metacheck's tests/testthat/test-module-prereg.R (plus module contracts)."""

from __future__ import annotations

from collections.abc import Iterator
from unittest import mock

import pandas as pd
import pytest

import metacheck as pc
from tests.mod_prereg.parity_support import LOCAL_MOCKS, mocked, plist, tp


@pytest.fixture(autouse=True)
def _online() -> Iterator[None]:
    # skip the DNS check in aspredicted_info()
    with mock.patch("metacheck.utils.online", return_value=True):
        yield


def run(paper: object, *mock_dirs: object) -> pc.module.ModuleOutput:
    with mocked(*mock_dirs):  # type: ignore[arg-type]
        return pc.module_run(paper, "prereg_check")


def osf_paper(guid: str) -> pc.Paper:
    return pc.test_paper(url=[f"https://osf.io/{guid}"])


def test_multiple_prereg() -> None:
    mo = run(pc.demopaper())
    assert len(mo.table) == 2
    assert mo.table["template_name"].tolist() == ["OSF Preregistration", "AsPredicted"]
    assert mo.table["id"].tolist() == ["48ncu", "by8i8v"]
    assert mo.traffic_light == "info"
    # the demo paper also links https://osf.io/5tbm9, which cannot be read
    assert mo.summary_text == (
        "We found 2 preregistrations. 1 registration link could not be accessed (private, "
        "embargoed, or withdrawn)."
    )


@pytest.mark.parametrize(
    ("guid", "template"),
    [
        ("5xysn", "Open-Ended Registration"),  # oer
        ("jez3g", "Prereg Challenge"),  # prc
        ("g59u6", "OSF Preregistration"),  # osf_pr_28
        ("7qcxa", "OSF Preregistration"),  # osf_pr_31
        ("dr42m", "OSF-Standard Pre-Data Collection Registration"),  # osf_pre
        ("7v28u", "Preregistration Template from AsPredicted.org"),  # prap
        ("vzb48", "Replication Recipe (Brandt et al., 2013): Pre-Registration"),  # rrbrandt
        (
            "r5bme",
            "Pre-Registration in Social Psychology (van 't Veer & Giner-Sorolla, 2016): "
            "Pre-Registration",
        ),  # vant veer (prsp)
    ],
)
def test_templates(guid: str, template: str) -> None:
    mo = run(osf_paper(guid))
    assert len(mo.table) == 1
    assert mo.table["template_name"].tolist() == [template]
    assert mo.table["id"].tolist() == [guid]


def test_blocks_format_extraction_maps_to_canonical_fields() -> None:
    # 9h2pj is a current OSF Preregistration (v4, blocks-format)
    mo = run(osf_paper("9h2pj"))
    assert len(mo.table) == 1
    assert mo.table["template_name"].tolist() == ["OSF Preregistration"]
    assert {
        "research_questions",
        "sample_size",
        "sample_size_text",
        "statistical_tests",
        "inference_criteria",
        "data_exclusion_criteria",
    } <= set(mo.table.columns)
    # the answer as written; no number, as the answer is not one (#889)
    assert mo.table["sample_size_text"].tolist() == ["The total sample size will be 400."]
    assert pd.isna(mo.table["sample_size"].iloc[0])
    assert pd.api.types.is_integer_dtype(mo.table["sample_size"])


def test_pages_format_extraction_maps_to_canonical_fields() -> None:
    # g59u6 is an older OSF Preregistration (pages-format, qN keys)
    mo = run(osf_paper("g59u6"))
    assert {
        "research_questions",
        "sample_size",
        "sample_size_text",
        "statistical_tests",
    } <= set(mo.table.columns)
    assert mo.table["sample_size_text"].iloc[0] != ""
    assert pd.api.types.is_integer_dtype(mo.table["sample_size"])


def test_aspredicted_on_osf_extraction_maps_to_canonical_fields() -> None:
    # 7v28u is an AsPredicted-on-OSF registration (pages, semantic word keys)
    mo = run(osf_paper("7v28u"))
    assert {"research_questions", "sample_size", "sample_size_text"} <= set(mo.table.columns)
    assert mo.table["sample_size_text"].iloc[0] != ""
    assert pd.api.types.is_integer_dtype(mo.table["sample_size"])


def test_multiple_papers() -> None:
    paper1 = pc.test_paper(url=["https://osf.io/48ncu"])
    paper2 = pc.test_paper(url=["https://aspredicted.org/by8i8v.pdf"])
    paper = pc.PaperList([paper1, paper2])
    mo = run(paper)
    assert len(mo.table) == 2
    assert set(mo.table["template_name"]) == {"OSF Preregistration", "AsPredicted"}
    assert "paper_id" in mo.table.columns
    assert set(mo.table["id"]) == {"48ncu", "by8i8v"}
    ids = set(pc.paper_id(paper))
    assert set(mo.table["paper_id"]) == ids
    assert set(mo.summary_table["paper_id"]) == ids
    assert mo.summary_table["preregistration"].tolist() == [1, 1]


def _lookup_as(type_: str):  # type: ignore[no-untyped-def]
    """A stand-in for _osf_lookup() that gives every id the type *type_*."""
    return lambda guid: {"type": type_, "info": None, "registrations": []}


def test_inaccessible_registration_link_is_reported() -> None:
    # metacheck#361: _osf_lookup() says "inaccessible" for a valid but unreadable id
    guid = "abcde"
    paper = osf_paper(guid)
    with mock.patch("metacheck.archives.osf._osf_lookup", _lookup_as("inaccessible")):
        mo = run(paper)
    assert "no registrations" not in mo.summary_text
    assert "could not be accessed" in mo.summary_text
    report = mo.report if isinstance(mo.report, list) else [mo.report]
    assert any("private, embargoed, or withdrawn" in str(r) for r in report)
    assert any(guid in str(r) for r in report)
    assert mo.traffic_light == "na"


def test_osf_lookup_one_request_gives_type_record_and_registrations() -> None:
    # metacheck #749: a refusal and a failed request are told apart (#361, #541), and a failed
    # request is not kept for the session
    from metacheck import utils
    from metacheck.archives import osf
    from metacheck.archives.osf import _osf_error_result, _osf_lookup, osf_cache_clear

    def page(url: str, simplify: bool = True) -> object:
        return _osf_error_result("forbidden" if "abcde" in url else "request_failed")

    with (
        utils.local_options({"metacheck.osf.delay": 0, "metacheck.osf.cache": True}),
        mock.patch.object(osf, "_osf_get_one_page", page),
        mock.patch("metacheck.http.sleep", lambda s: None),
    ):
        osf_cache_clear()
        kinds = [_osf_lookup("abcde")["type"], _osf_lookup("fghij")["type"]]
        assert kinds == ["inaccessible", "unreachable"]
        kept, not_kept = (osf._osf_guid_cache_key(k) for k in ("abcde|", "fghij|"))
        assert kept in osf._OSF_LOOKUP_CACHE
        assert not_kept not in osf._OSF_LOOKUP_CACHE
        osf_cache_clear()
        assert kept not in osf._OSF_LOOKUP_CACHE

    # a project: its registrations come with the answer, each in the form a request for that
    # record alone gives
    def record(id_: str, type_: str, embeds: object = None) -> dict[str, object]:
        out: dict[str, object] = {
            "id": id_,
            "type": type_,
            "attributes": {
                "title": "T",
                "registration_supplement": "OSF Preregistration",
                "registration_responses": {"q1": "a", "q2": ["b", "c"]},
            },
        }
        if embeds is not None:
            out["embeds"] = embeds
        return out

    asked: list[str] = []

    def project_page(url: str, simplify: bool = True) -> object:
        asked.append(url)
        regs = {"data": [record("reg01", "registrations")], "links": {"meta": {"total": 1}}}
        return {"data": record("proj1", "nodes", {"registrations": regs})}

    with (
        utils.local_options({"metacheck.osf.delay": 0, "metacheck.osf.cache": True}),
        mock.patch.object(osf, "_osf_get_one_page", project_page),
    ):
        out = [_osf_lookup("https://osf.io/proj1/"), _osf_lookup("proj1")]
        osf_cache_clear()
    assert out[0]["type"] == "nodes"
    assert out[0]["registrations"][0]["id"] == "reg01"
    assert out[0]["registrations"][0]["attributes"]["registration_responses"]["q2"] == ["b", "c"]
    # asked once: the second call is answered from the session
    assert len(asked) == 1
    assert "guids/proj1/?embed=registrations" in asked[0]


def test_a_link_the_osf_did_not_answer_for_is_not_called_private() -> None:
    # a failed request says nothing about the link: the type is "unreachable", and the
    # report says the link could not be checked (metacheck #541)

    guid = "klmno"
    paper = osf_paper(guid)
    with mock.patch("metacheck.archives.osf._osf_lookup", _lookup_as("unreachable")):
        mo = run(paper)
    assert "no registrations" not in mo.summary_text
    assert "could not be checked, because the OSF did not answer" in mo.summary_text
    report = mo.report if isinstance(mo.report, list) else [mo.report]
    assert not any("private, embargoed, or withdrawn" in str(r) for r in report)
    assert "could not be accessed" not in mo.summary_text
    assert any(guid in str(r) for r in report)


def test_combine_more_than_10_osf_registrations() -> None:
    # metacheck#262: >10 registrations of different templates combine
    reg_urls = [
        f"https://osf.io/{g}"
        for g in (
            "bdvxs", "wrh4x", "trwb4", "z2bsa", "jez3g", "9bg3z", "7qcxa", "a6y7r", "4v3sg",
            "hwu9x", "yab8q",
        )
    ]  # fmt: skip
    # four of them are Open-Ended Registrations, which count only when the article says the
    # study was preregistered (#324)
    mo = run(pc.test_paper("All studies were preregistered.", url=reg_urls))
    assert mo.summary_table["preregistration"].tolist() == [11]
    assert len(mo.table) == 11
    assert "paper_id" in mo.table.columns


# -- beyond the R tests: every branch of the summary --------------------------------


def test_no_links() -> None:
    paper = tp([], "p_none", ["No links here."])
    mo = pc.module_run(paper, "prereg_check")  # no request is made
    assert mo.traffic_light == "na"
    assert mo.summary_text == "No preregistration links were found."
    assert mo.table is None
    assert mo.summary_table["preregistration"].tolist() == [0]


def test_no_registrations() -> None:
    # a project from which no registration was made (pngda now finds the registration made
    # from it, #749)
    mo = run(osf_paper("projn"), LOCAL_MOCKS)
    assert mo.traffic_light == "na"
    assert mo.summary_text == "We found 1 OSF link, but no registrations."
    assert mo.summary_table["preregistration"].tolist() == [0]


def test_mixed_accessible_and_inaccessible() -> None:
    urls = ["https://osf.io/48ncu", "https://osf.io/3cz2e", "https://osf.io/8c3kb"]
    mo = run(tp(urls, "p_mixed"))
    assert mo.traffic_light == "info"
    # 3cz2e is a project from which the Open-Ended Registration 8c3kb was made; the article does
    # not say the study was preregistered, so it is not counted (#749, #324)
    assert mo.summary_text == (
        "We found 1 preregistration. 1 Open-Ended Registration was not counted."
    )
    assert mo.table["counted"].tolist() == [True, False]
    assert (
        "<a href='https://osf.io/8c3kb' target='_blank'>osf.io/8c3kb</a> is an Open-Ended "
        "Registration. This template is also used to store a fixed copy of files, and the "
        "article does not say the study was preregistered, so it is not counted as a "
        "preregistration."
    ) in mo.report


def test_aspredicted_only() -> None:
    # U109: metacheck stops on osf_type(character(0)) ("argument is of length zero")
    mo = run(tp(["https://aspredicted.org/by8i8v.pdf"], "p_ap"))
    assert mo.traffic_light == "info"
    assert mo.table["id"].tolist() == ["by8i8v"]
    assert mo.summary_table["preregistration"].tolist() == [1]


def test_osf_only_paper_needs_no_aspredicted() -> None:
    # U109: metacheck always calls aspredicted_info(), which fails when
    # aspredicted.org is not reachable, even for a paper without AsPredicted links
    from unittest import mock

    with mock.patch("metacheck.utils.online", return_value=False):
        mo = run(tp(["https://osf.io/48ncu"], "p_osf"))
    assert mo.traffic_light == "info"
    assert mo.summary_table["preregistration"].tolist() == [1]


def test_several_aspredicted_links_one_row_each() -> None:
    # U109: metacheck pastes every AsPredicted prereg into one row ("by8i8v\n\nve2qn")
    # whose joined link matches no paper (count 0)
    urls = [
        "https://aspredicted.org/by8i8v.pdf",
        "https://aspredicted.org/ve2qn.pdf",
        "https://osf.io/pngda",
    ]
    mo = run(tp(urls, "p_ap2"))
    # pngda is a project: the registration made from it (48ncu) is read first (#749)
    assert mo.table["id"].tolist() == ["48ncu", "by8i8v", "ve2qn"]
    assert mo.table["paper_id"].tolist() == ["p_ap2", "p_ap2", "p_ap2"]
    assert mo.summary_table["preregistration"].tolist() == [3]


def test_unreadable_aspredicted_link_is_named_with_its_reason_not_counted() -> None:
    # metacheck: it was a row with every field empty, counted as a preregistration found
    def fake_info(urls: object, *args: object, **kwargs: object) -> pd.DataFrame:
        rows = []
        for u in list(urls):  # type: ignore[call-overload]
            if "abc12" in u:
                rows.append(
                    {
                        "ap_url": u,
                        "AP_title": "Study A",
                        "AP_created": "2017/08/18 06:55 (PT)",
                        "AP_registered": "2017-08-18",
                        "AP_analyses": "ANOVA",
                        "AP_outliers": None,
                        "AP_secondary": "Exploratory: domains",
                        "AP_sample_size": "35",
                        "error": None,
                    }
                )
            else:
                rows.append({"ap_url": u, "error": "Not Found"})
        return pd.DataFrame(rows)

    urls = ["https://aspredicted.org/abc12.pdf", "https://aspredicted.org/zzz99.pdf"]
    with (
        mock.patch("metacheck.archives.aspredicted.aspredicted_info", fake_info),
        mock.patch("metacheck.archives.osf.osf_type", lambda ids, *a, **k: "nodes"),
    ):
        mo = pc.module_run(tp(urls, "p_ap3"), "prereg_check")
        assert len(mo.table) == 1
        assert mo.summary_table["preregistration"].tolist() == [1]
        assert "1 AsPredicted link could not be read" in mo.summary_text
        assert "zzz99.pdf (Not Found)" in str(mo.report)
        # version 1.05 of AsPredicted's questions asks about secondary analyses
        assert mo.table["exploratory_analyses"].tolist() == ["Exploratory: domains"]
        assert mo.table["date_registered"].tolist() == ["2017-08-18"]

        # nothing could be read: not "0 OSF links"
        mo = pc.module_run(tp(urls[1:], "p_ap4"), "prereg_check")
        assert mo.summary_text.startswith(
            "We found 1 OSF or AsPredicted link, but no accessible registrations"
        )
        assert mo.summary_table["preregistration"].tolist() == [0]
        assert "zzz99.pdf (Not Found)" in str(mo.report)


def test_withdrawn_registration() -> None:
    mo = run(osf_paper("wdrwn"), LOCAL_MOCKS)
    assert mo.table["description"].tolist() == ["WITHDRAWN"]
    assert mo.table["embargo_end_date"].tolist() == [""]


def test_schemas_are_fetched_once() -> None:
    urls = ["https://osf.io/blkss", "https://osf.io/pagss"]
    papers = plist(tp(urls, "p1"), tp(["https://osf.io/blkss"], "p2"))
    with mocked(LOCAL_MOCKS) as router:
        mo = pc.module_run(papers, "prereg_check")
        urls = [str(c.request.url) for c in router.calls]
    # one request per linked id (#749), one per schema
    assert len([u for u in urls if "/guids/blkss/" in u]) == 1
    assert not [u for u in urls if "/registrations/blkss" in u]
    assert len([u for u in urls if "/schemas/" in u]) == 2
    # the same link in two papers joins to both (R: left_join() duplicates the row)
    assert mo.table["id"].tolist() == ["blkss", "blkss", "pagss"]
    assert mo.table["paper_id"].tolist() == ["p1", "p2", "p1"]
    assert mo.summary_table["preregistration"].tolist() == [2, 1]


def test_report_structure() -> None:
    mo = run(pc.demopaper())
    from metacheck.report import ReportTable

    assert mo.report[0].startswith("We found 2 preregistrations.")
    tables = [b for b in mo.report if isinstance(b, ReportTable)]
    link_table, sample_table, full_table = tables
    assert list(link_table.data.columns) == ["id", "title", "template"]
    assert link_table.data["id"].iloc[0] == (
        "<a href='https://osf.io/48ncu' target='_blank'>48ncu</a>"
    )
    assert list(sample_table.data.columns) == ["id", "sample_size"]
    assert list(full_table.data.columns) == ["Field", "Preregistration 1", "Preregistration 2"]
    assert full_table.maxrows == 5
    # all-NA columns are left out of the full preregistration table, and the two that say how
    # the registration was found
    non_empty = {c for c in mo.table.columns if mo.table[c].notna().any()}
    assert set(full_table.data["Field"]) == non_empty - {"via_project", "counted"}
    assert mo.report[-1].startswith('::: {.callout-tip title="Learn More" collapse="true"}')


def test_module_contract() -> None:
    from metacheck.packs.check import run_issues

    demo = pc.demopaper()
    with mocked():
        issues = run_issues(pc.module_info("prereg_check"), [("demopaper()", demo)])
    assert not [str(i) for i in issues if i.level == "error"]


def test_module_metadata() -> None:
    info = pc.module_info("prereg_check")
    assert info.title == "Preregistration Check"
    assert info.keywords == ("method",)
    assert info.requires == ("network",)
    assert info.section == "method"


def test_table_dtypes() -> None:
    mo = run(pc.demopaper())
    assert all(
        pd.api.types.is_string_dtype(mo.table[c])
        for c in mo.table.columns
        if c not in ("counted", "sample_size")
    )
    assert pd.api.types.is_integer_dtype(mo.table["sample_size"])
    # whether each registration counts as a preregistration (#324)
    assert pd.api.types.is_bool_dtype(mo.table["counted"])


def test_aspredicted_info_messages_are_suppressed(capsys: pytest.CaptureFixture[str]) -> None:
    # R: table_ap <- suppressMessages(aspredicted_info(links_ap$href)); the
    # messages would be "Starting AsPredicted retrieval ...", "* Retrieving
    # info from ..." and "...AsPredicted retrieval complete!" (or "No valid
    # AsPredicted links" for a paper with only OSF links)
    from metacheck.config import verbose

    old = verbose()
    try:
        verbose(True)
        run(pc.demopaper())  # an AsPredicted and an OSF link
        run(osf_paper("48ncu"))
    finally:
        verbose(old)
    assert "AsPredicted" not in capsys.readouterr().err


# -- metacheck 0.5: projects, Open-Ended Registrations, what the article says (#749, #324) ----


def _reg(id_: str, template: str = "OSF Preregistration") -> dict[str, object]:
    return {
        "id": id_,
        "type": "registrations",
        "attributes": {"title": f"Registration {id_}", "registration_supplement": template},
    }


_OSF = {
    "proj1": {"type": "nodes", "info": None, "registrations": [_reg("reg01")]},
    "proj2": {"type": "nodes", "info": None, "registrations": []},
    "open1": {
        "type": "registrations",
        "info": _reg("open1", "Open-Ended Registration"),
        "registrations": [],
    },
    "reg01": {"type": "registrations", "info": _reg("reg01"), "registrations": []},
    "reg02": {"type": "registrations", "info": _reg("reg02"), "registrations": []},
}


def _fake_lookup(guid: object) -> dict[str, object]:
    import re

    from metacheck.archives.osf import osf_check_id

    checked = osf_check_id(guid)
    checked = checked[0] if isinstance(checked, list) else checked
    return _OSF[re.sub(r"[?/].*$", "", checked)]  # type: ignore[return-value]


def _said(*text: str, paper: object = None) -> pc.module.ModuleOutput:
    with mock.patch("metacheck.archives.osf._osf_lookup", _fake_lookup):
        return pc.module_run(
            paper if paper is not None else pc.test_paper(list(text)), "prereg_check"
        )


def test_a_linked_projects_registration_is_read() -> None:
    mo = _said("The review was registered with the Open Science Framework (https://osf.io/proj1/).")
    assert mo.summary_table["preregistration"].tolist() == [1]
    assert mo.table["id"].tolist() == ["reg01"]
    assert mo.table["via_project"].tolist() == ["proj1"]
    assert mo.table["paper_id"].tolist() == mo.summary_table["paper_id"].tolist()
    assert any("links the OSF project" in str(r) for r in mo.report)
    assert mo.traffic_light == "info"
    # the project and its registration both linked: counted once, as linked
    mo = _said(
        "We preregistered the study (https://osf.io/reg01).", "Files are at https://osf.io/proj1."
    )
    assert len(mo.table) == 1
    assert not any("links the OSF project" in str(r) for r in mo.report)


def test_a_project_called_registered_without_a_registration_is_yellow() -> None:
    mo = _said("The protocol was prospectively registered online on OSF (https://osf.io/proj2/).")
    assert mo.traffic_light == "yellow"
    assert mo.summary_table["preregistration"].tolist() == [0]
    assert mo.summary_table["project_without_registration"].tolist() == [1]
    assert any("is a project, not a registration" in str(r) for r in mo.report)
    # a project linked for data is not flagged, nor one the article says was not registered
    mo = _said("All data are available at https://osf.io/proj2/.")
    assert mo.traffic_light == "na"
    assert mo.summary_table["project_without_registration"].tolist() == [0]
    mo = _said("The review was not registered (see https://osf.io/proj2/ for the data).")
    assert mo.summary_table["project_without_registration"].tolist() == [0]


def test_what_the_article_says_about_preregistration() -> None:
    mo = _said("This study was not preregistered.")
    assert mo.summary_table["not_preregistered"].tolist() == [True]
    assert mo.summary_table["not_preregistered_statement"].tolist() == [
        "This study was not preregistered."
    ]
    assert any("states that the study was not preregistered" in str(r) for r in mo.report)
    for s in (
        "A review protocol was not pre-registered for this review.",
        "The review protocol was not registered.",
        "None of the experiments was preregistered.",
    ):
        assert _said(s).summary_table["not_preregistered"].tolist() == [True], s
    # a denial of something else in the sentence is none
    for s in (
        "We preregistered the hypotheses.",
        "Participants were not registered at the clinic.",
        "We ran a study.",
        "The plan was preregistered, and there were no deviations from the preregistration.",
        "From our sample of 60 participants, none met the pre-registered exclusion criteria.",
        "These results were not confirmed by our preregistered analyses.",
    ):
        assert _said(s).summary_table["not_preregistered"].tolist() == [False], s
    # a part that was not preregistered, in a study that was
    mo = _said("The study was preregistered.", "These analyses were not preregistered.")
    assert mo.summary_table["not_preregistered"].tolist() == [False]


def test_a_registered_report_by_article_type_or_title() -> None:
    p = pc.test_paper("We ran a study.")
    p.info["article_type"] = "Registered Report"
    assert pc.module_run(p, "prereg_check").summary_table["registered_report"].tolist() == [True]
    p.info["article_type"] = "research-article"
    assert pc.module_run(p, "prereg_check").summary_table["registered_report"].tolist() == [False]
    p.info["title"] = "Registered report: does X cause Y?"
    mo = pc.module_run(p, "prereg_check")
    assert mo.summary_table["registered_report"].tolist() == [True]
    assert "The article is a Registered Report." in mo.report
    # something the article says turns "na" into "info"
    assert mo.traffic_light == "info"


def test_an_open_ended_registration_counts_only_when_preregistration_is_claimed() -> None:
    # metacheck #324
    mo = _said(
        "The design and analysis plans for the experiments were not preregistered.",
        "Data are at https://osf.io/open1.",
    )
    assert mo.summary_table["preregistration"].tolist() == [0]
    assert mo.summary_table["open_ended_not_counted"].tolist() == [1]
    assert mo.table["counted"].tolist() == [False]
    assert any("is an Open-Ended Registration" in str(r) for r in mo.report)
    assert _said("The data are stored at https://osf.io/open1.").summary_table[
        "preregistration"
    ].tolist() == [0]
    mo = _said("The hypotheses were preregistered at https://osf.io/open1.")
    assert mo.summary_table["preregistration"].tolist() == [1]
    assert mo.table["counted"].tolist() == [True]
    mo = _said("We preregistered the hypotheses.", "Materials: https://osf.io/open1.")
    assert mo.summary_table["preregistration"].tolist() == [1]
    # a dedicated template counts whatever the article says
    assert _said("Files are at https://osf.io/reg02.").summary_table[
        "preregistration"
    ].tolist() == [1]


def test_a_list_of_papers_one_row_each() -> None:
    ps = plist(
        pc.test_paper("This study was not preregistered."),
        pc.test_paper("The protocol was registered on OSF (https://osf.io/proj1)."),
    )
    mo = _said(paper=ps)
    assert mo.summary_table["preregistration"].tolist() == [0, 1]
    assert mo.summary_table["not_preregistered"].tolist() == [True, False]
    assert "1 article states that the study was not preregistered." in mo.report


def test_registration_numbers_of_other_registries_are_named_not_counted() -> None:
    from metacheck import utils

    with (
        utils.local_options({"metacheck.snapshot.url": False}),
        mock.patch("metacheck.prereg.ctgov._ctgov_fetch", lambda ids: {}),
        mock.patch("metacheck.prereg.prospero._prospero_fetch", lambda id: "not found on PROSPERO"),
        mock.patch("metacheck.prereg.isrctn._isrctn_fetch", lambda keys: {}),
        mock.patch("metacheck.prereg.drks._drks_fetch", lambda id: "not found on DRKS"),
    ):
        p = pc.test_paper(
            [
                "The trial was registered at ClinicalTrials.gov (NCT01234567).",
                "The review protocol is in PROSPERO (CRD42020123456).",
            ]
        )
        mo = pc.module_run(p, "prereg_check")
        assert mo.traffic_light == "info"
        assert mo.summary_table["preregistration"].tolist() == [0]
        assert mo.summary_table["registrations_other"].tolist() == [2]
        assert mo.summary_table["registration_ids"].tolist() == ["NCT01234567; CRD42020123456"]
        assert mo.registrations["id"].tolist() == ["NCT01234567", "CRD42020123456"]
        assert "No OSF or AsPredicted preregistration links were found." in mo.summary_text
        assert (
            "2 registrations in other registries (ClinicalTrials.gov, PROSPERO)" in mo.summary_text
        )
        from metacheck.report import ReportTable

        report = "\n".join(
            b.data.to_string() if isinstance(b, ReportTable) else str(b) for b in mo.report
        )
        assert "https://clinicaltrials.gov/study/NCT01234567" in report
        assert "cannot read yet" in report

        # none: as before
        mo = pc.module_run(pc.test_paper("We ran a study."), "prereg_check")
        assert mo.traffic_light == "na"
        assert mo.summary_text == "No preregistration links were found."
        assert mo.summary_table["registrations_other"].tolist() == [0]
        assert mo.summary_table["registration_ids"].tolist() == [""]

        # with an OSF registration, both are reported
        reg = _reg("reg01")
        with mock.patch(
            "metacheck.archives.osf._osf_lookup",
            lambda guid: {"type": "registrations", "info": reg, "registrations": []},
        ):
            mo = pc.module_run(
                pc.test_paper(
                    [
                        "We preregistered the study (https://osf.io/reg01).",
                        "The trial is registered as ISRCTN12345678.",
                    ]
                ),
                "prereg_check",
            )
        assert mo.summary_table["preregistration"].tolist() == [1]
        assert mo.summary_table["registrations_other"].tolist() == [1]
        assert (
            "We found 1 preregistration. We found 1 registration in other registries (ISRCTN registry)."
            in mo.summary_text
        )

        # a list of papers: one row each
        ps = plist(
            pc.test_paper("We ran a study."),
            pc.test_paper("Registered at DRKS00012345 and NCT01234567."),
        )
        mo = pc.module_run(ps, "prereg_check")
        assert mo.summary_table["registrations_other"].tolist() == [0, 2]
        assert mo.summary_table["registration_ids"].tolist() == ["", "DRKS00012345; NCT01234567"]


def test_trial_only_mentioned_is_shown_apart_and_not_counted() -> None:
    from metacheck import utils

    with (
        utils.local_options({"metacheck.snapshot.url": False}),
        mock.patch("metacheck.prereg.ctgov._ctgov_fetch", lambda ids: {}),
        mock.patch("metacheck.prereg.prospero._prospero_fetch", lambda id: "not found on PROSPERO"),
        mock.patch("metacheck.prereg.isrctn._isrctn_fetch", lambda keys: {}),
        mock.patch("metacheck.prereg.drks._drks_fetch", lambda id: "not found on DRKS"),
    ):
        p = pc.test_paper(
            [
                "This trial was registered at ClinicalTrials.gov (NCT01234567).",
                "A previous phase II trial (NCT07654321) found a large effect.",
            ]
        )
        mo = pc.module_run(p, "prereg_check")
        assert mo.summary_table["registrations_other"].tolist() == [1]
        assert mo.summary_table["registration_ids"].tolist() == ["NCT01234567"]
        assert mo.registrations["role"].tolist() == ["registration", "mentioned"]
        report = "\n".join(str(b) for b in mo.report)
        assert "Other registered studies named in the article" in report

        # only mentioned: nothing counted, and the traffic light stays na
        mo = pc.module_run(
            pc.test_paper("Several phase 1 trials are ongoing (NCT03008122, NCT02952833)."),
            "prereg_check",
        )
        assert mo.summary_table["registrations_other"].tolist() == [0]
        assert mo.traffic_light == "na"
        assert mo.summary_text == "No preregistration links were found."


def test_sample_size_split_numeric_and_text() -> None:
    from metacheck.modules._prereg import (
        _prereg_sample_count,
        _prereg_split_sample_size,
        osf_prereg_extract,
    )

    assert _prereg_sample_count(
        [
            "120",
            "120.",
            " 1,200 ",
            "1.200",
            "1 200",
            "12,5",
            "14 people",
            "N = 72",
            "",
            None,
            "12345678",
            "0120",
        ]
    ) == [120, 120, 1200, 1200, 1200, None, None, None, None, None, None, 120]
    assert _prereg_sample_count([]) == []

    x = _prereg_split_sample_size({"id": "a", "sample_size": "60"})
    assert x["sample_size"] == 60
    assert x["sample_size_text"] == "60"
    assert _prereg_split_sample_size({"id": "a"}) == {"id": "a"}
    assert _prereg_split_sample_size(x) == x

    # the van 't Veer template, read by its own extractor
    info = {
        "id": "abcde",
        "attributes": {"registration_responses": {"84-34": "200"}},
        "relationships": {"registration_schema": {"data": {"id": "5730e99a9ad5a102c5745a8a"}}},
    }
    ext = osf_prereg_extract(info)
    assert ext["sample_size"].values == (200,)  # type: ignore[union-attr]
    assert ext["sample_size_text"].values == ("200",)  # type: ignore[union-attr]

    # in prereg_check's table, which can now be combined with another registry's
    answers = [
        "120",
        "1,200",
        "14 people",
        "Our target sample size is 24 teams with 3 team members each (N = 72).",
    ]

    def fake_ap(urls: object, *a: object, **k: object) -> pd.DataFrame:
        u_list = [f"https://{u.removeprefix('https://')}" for u in list(urls)]  # type: ignore[call-overload]
        return pd.DataFrame(
            {
                "ap_url": pd.Series(u_list, dtype="string"),
                "AP_title": pd.Series(
                    [f"Study {i + 1}" for i in range(len(u_list))], dtype="string"
                ),
                "AP_created": pd.Series(["2020-01-01"] * len(u_list), dtype="string"),
                "AP_hypotheses": pd.Series(["H1"] * len(u_list), dtype="string"),
                "AP_sample_size": pd.Series(answers[: len(u_list)], dtype="string"),
            }
        )

    paper = pc.test_paper(
        " ".join(f"https://aspredicted.org/{c}.pdf" for c in ("a1b2c", "d3e4f", "g5h6i", "j7k8l"))
    )
    with mock.patch("metacheck.archives.aspredicted.aspredicted_info", fake_ap):
        mo = pc.module_run(paper, "prereg_check")
    assert [None if pd.isna(v) else int(v) for v in mo.table["sample_size"].tolist()] == [
        120,
        1200,
        None,
        None,
    ]
    assert mo.table["sample_size_text"].tolist() == answers
    from metacheck._r.frames import bind_rows

    both = bind_rows(
        [
            mo.table,
            pd.DataFrame(
                {
                    "id": pd.Series(["ISRCTN1"], dtype="string"),
                    "sample_size": pd.Series([50], dtype="Int64"),
                }
            ),
        ]
    )
    assert [None if pd.isna(v) else int(v) for v in both["sample_size"].tolist()] == [
        120,
        1200,
        None,
        None,
        50,
    ]
    from metacheck.report import ReportTable

    report_str = "\n".join(
        "\n".join(str(v) for col in b.data.columns for v in b.data[col].tolist())
        if isinstance(b, ReportTable)
        else str(b)
        for b in mo.report
    )
    assert "24 teams with 3 team members" in report_str
