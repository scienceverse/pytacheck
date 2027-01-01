"""Review checks of prereg_check branches found by the adversarial review.

The same scenarios are parity cases (parity/cases/mod_prereg_review.yaml);
these assert the R behaviour directly, on the synthetic recordings of
tests/mod_prereg/make_review_mocks.py and metacheck's recordings.
"""

from __future__ import annotations

import pytest

from tests.mod_prereg.parity_support import run_prereg, run_prereg_tables


def test_view_only_link_keeps_its_token_and_does_not_join() -> None:
    url = "https://osf.io/vwonl/?view_only=abc123"
    mo = run_prereg(papers=[{"url": [url], "id": "p_vwonl"}], mock="local")
    assert mo.table["id"].tolist() == ["vwonl"]
    assert mo.table["link"].tolist() == ["https://osf.io/vwonl"]
    # U110: joined by the OSF id (metacheck's join by link text leaves paper_id NA)
    assert mo.table["paper_id"].tolist() == ["p_vwonl"]
    assert mo.summary_table["preregistration"].tolist() == [1]
    assert mo.summary_text == "We found 1 preregistration."


def test_registration_without_data_is_not_a_registration() -> None:
    # an answer without a record: metacheck 0.5 (#749) reads its type from the one answer,
    # which names none (before, R fell through to dplyr::count(), which failed)
    mo = run_prereg(papers=[{"url": ["https://osf.io/emptd"], "id": "p"}], mock="local")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "We found 1 OSF link, but no registrations."


def test_registration_without_data_next_to_a_readable_one() -> None:
    urls = ["https://osf.io/emptd", "https://osf.io/blkss"]
    mo = run_prereg(papers=[{"url": urls, "id": "p"}], mock="local")
    assert mo.table["id"].tolist() == ["blkss"]
    assert mo.summary_text == "We found 1 preregistration."


def test_field_slugged_to_paper_id() -> None:
    # metacheck's left_join() makes paper_id.x / paper_id.y, so count(paper_id)
    # fails; U110: the registration's field is kept as paper_id.x
    mo = run_prereg(papers=[{"url": ["https://osf.io/pidsl"], "id": "p"}], mock="local")
    assert mo.table["paper_id"].tolist() == ["p"]
    assert "paper_id.x" in mo.table.columns
    assert mo.summary_table["preregistration"].tolist() == [1]


def test_label_case_mapping() -> None:
    mo = run_prereg(papers=[{"url": ["https://osf.io/unicd"], "id": "p"}], mock="local")
    assert "istanbul_study" in mo.table.columns
    assert mo.table["sample_size_text"].tolist() == ["answer 4 answer 5"]
    assert mo.table["sample_size"].isna().tolist() == [True]


def test_same_aspredicted_link_in_two_papers_joins_to_both() -> None:
    ap = "https://aspredicted.org/by8i8v.pdf"
    mo = run_prereg(
        papers=[
            {"url": [ap, "https://osf.io/48ncu"], "id": "paper_a"},
            {"url": [ap], "id": "paper_b"},
        ]
    )
    assert mo.table["paper_id"].tolist() == ["paper_a", "paper_a", "paper_b"]
    assert mo.summary_table["preregistration"].tolist() == [2, 1]
    assert mo.summary_text == "We found 3 preregistrations."


def test_inaccessible_link_twice_is_named_twice() -> None:
    papers = [{"url": ["https://osf.io/3cz2e"], "id": "p", "text": ["See osf.io/3cz2e."]}]
    mo = run_prereg(papers=papers)
    assert mo.traffic_light == "na"
    # 3cz2e is a project; the Open-Ended Registration made from it is read once (#749, #324)
    assert mo.summary_text == (
        "We found 0 preregistrations. 1 Open-Ended Registration was not counted."
    )
    assert mo.table["id"].tolist() == ["8c3kb"]


def test_report_tables() -> None:
    tables = run_prereg_tables(demo=True)
    assert [list(t.columns) for t in tables] == [
        ["id", "title", "template"],
        ["id", "sample_size"],
        ["Field", "Preregistration 1", "Preregistration 2"],
    ]
    assert tables[0]["id"].str.startswith("<a href='https://").all()
    # line breaks in cells are shown as <br>
    assert not tables[2].iloc[:, 1:].apply(lambda s: s.str.contains("\n").any()).any()


# --- second review pass ---------------------------------------------------------------


def test_report_keeps_the_empty_block_of_a_missing_sample_size_table() -> None:
    # c(..., scroll_table(NULL), ...) keeps scroll_table()'s "" (NULLs vanish)
    papers = [{"url": ["https://osf.io/5xysn"], "id": "p_oer", "text": ["We preregistered it."]}]
    mo = run_prereg(papers=papers)
    assert "sample_size" not in mo.table.columns
    assert mo.report[2].startswith("Meta-scientific research")
    assert mo.report[3] == ""  # where the sample size table would be


def test_empty_paperlist_has_an_empty_summary() -> None:
    # U79: R's data.frame(paper_id = NULL, preregistration = 0) stops
    # ("arguments imply differing number of rows: 0, 1")
    import metacheck as pc
    from metacheck.modules.prereg_check import _no_prereg_summary

    summary = _no_prereg_summary(pc.PaperList([]))
    assert summary.columns.tolist() == ["paper_id", "preregistration"]
    assert len(summary) == 0
    mo = pc.module_run(pc.PaperList([]), "prereg_check")
    assert mo.traffic_light == "na"
    assert mo.summary_text == "No preregistration links were found."
    assert len(mo.summary_table) == 0


@pytest.mark.parametrize(
    ("module", "summary_text"),
    [
        ("prereg_check", "No preregistration links were found."),
        (
            "reg_check",
            "No preregistrations that could be read were found on the OSF or AsPredicted, "
            "so nothing was compared with the paper.",
        ),
    ],
)
def test_paper_without_info_runs(module: str, summary_text: str) -> None:
    # U79: paper() has no info row, so paper_id() is empty and R's
    # data.frame(paper_id = NULL, ...) stops ("arguments imply differing number
    # of rows: 0, 1"; reg_check runs prereg_check)
    import metacheck as pc

    paper = pc.paper()
    mo = pc.module_run(paper, module)
    assert mo.traffic_light == "na"
    assert mo.summary_text == summary_text
    assert mo.summary_table["paper_id"].tolist() == [paper.paper_id]


def test_deparse_str_uses_r_escapes() -> None:
    from metacheck.modules._prereg import _deparse_str

    # expected values from R 4.5 deparse() in a UTF-8 locale
    assert _deparse_str("a\ab\bc\fd\ve\x01f\x7fg") == r'"a\ab\bc\fd\ve\001f\177g"'
    assert _deparse_str("h\x85i\u2028j\u2029k") == r'"h\u0085i\u2028j\u2029k"'
    assert _deparse_str("\u0378\ufffe\U000e01f0") == r'"\u0378\ufffe\U{0e01f0}"'
    # format, private-use, emoji and Unicode 15.1 characters are written as is
    kept = "\u200b\u00ad\ue000\U0001f600\u2ffc\U0002ebf0\u00a0"
    assert _deparse_str(kept) == f'"{kept}"'
    assert _deparse_str('q"b\\s\n\t\r') == r'"q\"b\\s\n\t\r"'


def test_non_string_schema_labels_are_coerced_like_r() -> None:
    from metacheck.modules._prereg import osf_blocks_labels, osf_pages_labels

    blocks = []
    for text in (2024, True, 1.5, 100000.0, 3000000000, None, False):
        blocks += [
            {"block_type": "question-label", "display_text": text},
            {"block_type": "short-text-input"},
        ]
    assert osf_blocks_labels(blocks) == {
        "1": "2024",
        "3": "TRUE",
        "5": "1.5",
        "7": "1e+05",
        "9": "3e+09",
        "11": None,
        "13": "FALSE",
    }
    pages = [{"questions": [{"qid": "a", "title": 5}, {"qid": "b", "title": 1e49}]}]
    labels = osf_pages_labels(pages)
    assert labels["a"] == labels["a.uploader"] == "5"
    assert labels["b"] == "1e+49"


def test_scalar_labels_end_up_as_slugged_fields() -> None:
    mo = run_prereg(papers=[{"url": ["https://osf.io/lblsc"], "id": "p"}], mock="local")
    assert {"2024", "true", "1_5", "1e_05", "3e_09", "false", "sample_size"} <= set(
        mo.table.columns
    )


def test_label_with_ffff() -> None:
    from metacheck.modules._prereg import osf_label_to_field

    # U111: R's utf8towcs() rejects U+FFFE/U+FFFF, which stopped the module;
    # metacheck 0.4 removes them from the label (other noncharacters are kept)
    assert osf_label_to_field("Sample " + chr(0xFFFF)) == "sample_size"
    assert osf_label_to_field("Notes" + chr(0xFFFE)) == "notes"
    assert osf_label_to_field("Notes " + chr(0x1FFFF)) == "notes"
    assert osf_label_to_field("Ab" + chr(0xFDD0) + "C") == "ab_c"
    mo = run_prereg(papers=[{"url": ["https://osf.io/lblnc"], "id": "p"}], mock="local")
    assert len(mo.table) == 1
