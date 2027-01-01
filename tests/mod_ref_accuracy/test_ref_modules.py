"""Port of the ref_consistency / ref_accuracy tests in tests/testthat/test-module-ref.R."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.modules import ref_accuracy as ra
from metacheck.report.blocks import ReportTable
from metacheck.utils import local_options
from tests.mod_ref_accuracy.edits import ra_demo, ra_report_tables, ra_set, ra_xrefs


@pytest.fixture(autouse=True)
def _offline_online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *_a, **_k: False)


# ---------------------------------------------------------------------------
# ref_consistency


def test_ref_consistency(demo: pc.Paper) -> None:
    module = "ref_consistency"
    assert module in pc.module_list()["name"].tolist()

    out = pc.module_run(demo, module)
    assert out.traffic_light == "yellow"
    # reference 1 has no citation linked to it, but its authors and year are in the text
    assert out.table["bib_id"].tolist() == [2, 4, 5]
    assert out.module == module
    assert list(out.table.columns) == ["paper_id", "bib_id", "reference", "contents", "text"]
    # U115: n_missing is there without missing citations (metacheck drops the column)
    assert list(out.summary_table.columns) == [
        "paper_id",
        "n_bib",
        "n_xrefs",
        "n_missing",
        "n_extra",
        "n_matched",
        "n_unread",
    ]
    assert out.summary_table.iloc[0, 1:].tolist() == [5, 1, 0, 3, 1, 0]


def test_ref_consistency_iteration(psychsci: pc.PaperList) -> None:
    module = "ref_consistency"
    papers = psychsci[[0, 2]]
    out1 = pc.module_run(papers[0], module)
    out2 = pc.module_run(papers[1], module)
    out3 = pc.module_run(papers, module)
    # the same rows (as sets: dplyr::setdiff() in R); a paper list's full join
    # lists every paper's bibliography rows before the unmatched citations
    t12 = pd.concat([out1.table, out2.table], ignore_index=True)
    assert len(t12) == len(out3.table)
    cols = list(t12.columns)
    pd.testing.assert_frame_equal(
        t12.sort_values(cols, ignore_index=True),
        out3.table.sort_values(cols, ignore_index=True),
        check_dtype=False,
    )
    assert out3.summary_table["paper_id"].tolist() == papers.names


def test_ref_consistency_green_and_na() -> None:
    cited = ra_xrefs(
        [1, 2, 4, 5], ["(DeBruine 2025)", "(Eagly and Wood 1999)", "(Lakens 2018)", "(Smith 2021)"]
    )
    out = pc.module_run(cited, "ref_consistency")
    assert out.traffic_light == "green"
    assert len(out.table) == 0
    assert out.summary_text.startswith("All cross-references were in the bibliography")
    assert out.report == [
        "This module relies on the references and citations having been read correctly from the "
        "file. Anything it flags may be a false positive, so check it against the paper.",
        "",
    ]
    # U115: the count columns are there when nothing is flagged
    assert out.summary_table.loc[0, ["n_missing", "n_extra"]].tolist() == [0, 0]

    out = pc.module_run(pc.test_paper("No references."), "ref_consistency")
    assert out.traffic_light == "na"
    assert out.summary_text == "No bibliography entries were detected"
    assert out.summary_table.loc[0, ["n_bib", "n_xrefs"]].tolist() == [0, 0]


def test_ref_consistency_missing_xrefs() -> None:
    # a citation with no bibliography id is "missing"; U115: so is one with an
    # unknown id (99), which metacheck never lists
    paper = ra_xrefs([None, 99], ["(Nobody 2020)", "(Ghost 2021)"])
    out = pc.module_run(paper, "ref_consistency")
    assert out.traffic_light == "yellow"
    assert out.summary_table.loc[0, ["n_missing", "n_extra"]].tolist() == [2, 3]
    (tbl,) = ra_report_tables(out)
    assert tbl["type"].tolist() == ["extra"] * 3 + ["missing"] * 2
    assert tbl["bib_id"].tolist()[-1] == 99
    assert tbl["reference or sentence"].tolist()[-1] == out.table["text"].tolist()[-1]


def test_ref_consistency_duplicate_bib_match_rows() -> None:
    # U114: ref_table() repeats a reference for each bib_match row; metacheck then
    # counts 7 references (n_bib) and lists reference 3 twice for the demo's 5
    out = pc.module_run(ra_demo(dup_match=[3, 4]), "ref_consistency")
    assert out.summary_table.loc[0, ["n_bib", "n_xrefs", "n_missing", "n_extra"]].tolist() == [
        5,
        1,
        0,
        3,
    ]
    assert out.table["bib_id"].tolist() == [2, 4, 5]


def test_ref_consistency_paperlist_fills_zero() -> None:
    papers = pc.PaperList([pc.demopaper(), ra_demo(empty=["bib"], paper_id="nobib")])
    out = pc.module_run(papers, "ref_consistency")
    st = out.summary_table.set_index("paper_id")
    # U115: its citation points at a reference that is not in the (empty) bibliography
    assert st.loc["nobib", ["n_bib", "n_xrefs", "n_missing", "n_extra"]].tolist() == [0, 1, 1, 0]


# ---------------------------------------------------------------------------
# ref_accuracy


def test_ref_accuracy_listed_and_requires_network() -> None:
    assert "ref_accuracy" in pc.module_list()["name"].tolist()
    info = pc.module_info("ref_accuracy")
    assert info.section == "reference"
    assert info.requires == ("network",)
    assert info.arg_defaults == {
        "paper": None,
        "max_authors": 6,
        "title_similarity": 0.7,
        "min_mismatches": 1,
        "year_tolerance": 1,
        "suggest_score": 70,
        "semantic_scholar": True,
        "llm": None,
    }


def test_ref_accuracy_no_references() -> None:
    paper = ra_demo(empty=["bib"], drop=["bib_match"])
    out = pc.module_run(paper, "ref_accuracy")
    assert out.traffic_light == "na"
    assert out.table is None
    assert out.summary_text == "We found no references"


def test_ref_accuracy_no_bib_match() -> None:
    paper = ra_demo(drop=["bib_match"])
    out = pc.module_run(paper, "ref_accuracy")
    assert out.traffic_light == "na"
    assert len(out.table) == len(paper["bib"])
    assert out.table["tier"].tolist() == [
        "not_checked",
        "not_checked",
        "not_checked",
        "none",
        "not_checked",
    ]
    assert out.summary_text.startswith(
        "The references were not looked up at Crossref, so their accuracy was not checked."
    )


def test_ref_accuracy_demo(demo: pc.Paper) -> None:
    out = pc.module_run(demo, "ref_accuracy")
    assert len(out.table) == len(demo["bib"])

    # Offline, the 2 cited DOIs missing from bib_match cannot be checked at doi.org
    # (tier == "unconfirmed"); bib 2 & 3 are checked ("provided"), bib 4 has no DOI
    # ("crossref") and an author mismatch (Lakens without Scheel/Isager)
    st = out.summary_table
    assert st["refs_checked"].tolist() == [2]
    assert st["no_doi"].tolist() == [1]
    assert st["incoherent"].tolist() == [1]
    assert out.traffic_light == "yellow"

    unconfirmed = out.table[out.table["tier"] == "unconfirmed"]
    assert len(unconfirmed) == 2
    assert (~unconfirmed["incoherent"]).all()
    assert (~unconfirmed["doi_mismatch"]).all()

    prose = " ".join(b for b in out.report if isinstance(b, str))
    assert "Check each possible citation error against the original source" in prose


def _checked_id(demo: pc.Paper) -> int:
    out = pc.module_run(demo, "ref_accuracy")
    return int(out.table["bib_id"][out.table["tier"] == "provided"].iloc[0])


def test_ref_accuracy_journal_mismatch(demo: pc.Paper) -> None:
    # a checked reference whose cited journal differs from its DOI's record is incoherent
    checked_id = _checked_id(demo)
    bad = ra_set(
        pc.demopaper(), "bib", checked_id, "container", "A Completely Different Journal Name"
    )
    out = pc.module_run(bad, "ref_accuracy")
    assert out.traffic_light == "yellow"
    assert out.summary_table["incoherent"].tolist() == [2]


def test_ref_accuracy_min_mismatches(demo: pc.Paper) -> None:
    # a lone author mismatch flags at the default (1) but not when set to 2 (deprecated)
    checked_id = _checked_id(demo)
    auth = ra_set(pc.demopaper(), "bib", checked_id, "authors", "Nonexistent, A; Madeup, B")
    loose = pc.module_run(auth, "ref_accuracy")
    with pytest.warns(UserWarning, match="deprecated"):
        strict = pc.module_run(auth, "ref_accuracy", min_mismatches=2)
    assert loose.summary_table["incoherent"].tolist() == [2]
    assert strict.summary_table["incoherent"].tolist() == [0]


def test_ref_accuracy_green_lists_references_without_doi() -> None:
    # Make all refs without DOI clean; a record with a subtitle after a colon has
    # title_agrees=True and same_title=True (charsim < 0.9), so suggestion depends on suggest_score
    paper = ra_demo(
        [
            ("bib", 1, "doi", ""),
            ("bib", 5, "doi", ""),
            ("bib", 4, "authors", "Lakens, Daniël; Scheel, Anne M.; Isager, Peder M."),
            (
                "bib_match",
                4,
                "title",
                "Equivalence Testing for Psychological Research: A Tutorial and Practical Guide",
            ),
            ("bib_match", 4, "score", 0.618),
        ]
    )
    paper.text["text"] = paper.text["text"].str.replace(r"https?://doi\.org/\S+", "", regex=True)
    paper.bib.loc[paper.bib["bib_id"].isin([2, 3]), "doi"] = [
        "10.1037/0003-066x.54.6.408",
        "10.1177/0956797614520714",
    ]
    out = pc.module_run(paper, "ref_accuracy")
    assert out.traffic_light == "green"
    assert out.summary_table["no_doi"].tolist() == [3]
    # same_title promotes the match even below suggest_score
    assert out.summary_table["doi_suggested"].tolist() == [1]

    # Raising title_similarity above the charsim with a slightly altered title drops the suggestion
    paper2 = ra_demo(
        [
            ("bib", 1, "doi", ""),
            ("bib", 5, "doi", ""),
            ("bib", 4, "authors", "Lakens, Daniël; Scheel, Anne M.; Isager, Peder M."),
            ("bib_match", 4, "score", 0.618),
        ]
    )
    paper2.text["text"] = paper2.text["text"].str.replace(r"https?://doi\.org/\S+", "", regex=True)
    paper2.bib.loc[paper2.bib["bib_id"].isin([2, 3]), "doi"] = [
        "10.1037/0003-066x.54.6.408",
        "10.1177/0956797614520714",
    ]
    out_sugg = pc.module_run(paper2, "ref_accuracy", suggest_score=60)
    assert out_sugg.summary_table["doi_suggested"].tolist() == [1]
    tbls = ra_report_tables(out_sugg)
    sugg_tbl = next(t for t in tbls if "Suggested DOI" in t.columns)
    assert "10.1177/2515245918770963" in sugg_tbl["Suggested DOI"].iloc[0]


def test_ref_accuracy_report_strikes_cited_values() -> None:
    paper = ra_demo(
        [
            ("bib", 3, "title", "Zzz"),
            ("bib", 3, "authors", "Nobody, X"),
            ("bib", 3, "container", "Journal of Nothing"),
            ("bib", 3, "year", 1990),
            ("bib_match", 3, "doi", "10.9999/other"),
        ]
    )
    with local_options({"metacheck.report_max_cell_chars": 2000}):
        out = pc.module_run(paper, "ref_accuracy")
    row = out.table[out.table["bib_id"] == 3].iloc[0]
    for flag in ("title", "author", "container", "year", "doi"):
        assert row[f"{flag}_mismatch"]
    tbl = ra_report_tables(out)[0]
    assert list(tbl.columns) == ["Reference as printed", "Printed → record", "Record"]
    wrong = tbl["Printed → record"].iloc[0]
    labels = [part.split(":</b>")[0] for part in wrong.split("<br>")]
    assert labels == ["<b>title", "<b>authors", "<b>journal", "<b>year", "<b>DOI"]
    assert (
        '<b>year:</b> <del style="color:#c00">1990</del> <ins style="color:#1a7f37">2014</ins>'
        in wrong
    )
    assert tbl["Record"].iloc[0] == (
        "<a href='https://doi.org/10.9999/other' target='_blank'>10.9999/other</a>"
    )
    blocks = out.report
    assert isinstance(blocks, list)
    inc_tbl = next(b for b in blocks if isinstance(b, ReportTable))
    assert inc_tbl.maxrows == 5 and inc_tbl.colwidths == [0.45, 0.4, 0.15]


def test_ref_accuracy_paperlist(psychsci: pc.PaperList) -> None:
    papers = pc.PaperList([*psychsci, pc.demopaper()])
    out = pc.module_run(papers, "ref_accuracy")
    assert out.summary_table["paper_id"].tolist() == papers.names
    # the same rows as running each paper on its own
    single = [pc.module_run(p, "ref_accuracy").table for p in papers]
    pd.testing.assert_frame_equal(
        pd.concat(single, ignore_index=True), out.table, check_dtype=False
    )


def test_ref_accuracy_does_not_mutate(demo: pc.Paper) -> None:
    before = demo.copy()
    pc.module_run(demo, "ref_accuracy")
    pc.module_run(demo, "ref_consistency")
    assert demo == before


# ---------------------------------------------------------------------------
# helpers (the R closures inside the module)


def test_clean_and_deaccent() -> None:
    assert [ra._clean(x) for x in ["<i>Gredebäck</i>, Æsop – “Quoted”.", None, "ΣΟΦΙΑ İnce"]] == [
        "gredeback, aesop 'quoted'",
        None,
        "σοφια ince",
    ]


def test_clean_folds_dashes_to_spaces() -> None:
    assert [
        ra._clean(x) for x in ["Retracted\u2014Evil", "Self-control: a well–studied topic"]
    ] == [
        "retracted evil",
        "self control: a well studied topic",
    ]


def test_norm_title_drops_footnote_superscripts_keeps_scientific() -> None:
    titles = [
        "Effects of sleep<sup>1</sup>",
        "Effects of sleep<sup>*</sup>",
        "R<sup>2</sup> values",
        None,
    ]
    assert [ra._norm_title(t) for t in titles] == [
        "effectsofsleep",
        "effectsofsleep",
        "r2values",
        None,
    ]


def test_ref_accuracy_duplicate_bib_match_rows() -> None:
    out = pc.module_run(
        ra_demo([("bib", 2, "container", "Psychological Review")], dup_match=[2, 3]),
        "ref_accuracy",
    )
    single = pc.module_run(
        ra_demo([("bib", 2, "container", "Psychological Review")]), "ref_accuracy"
    )
    assert out.table["bib_id"].tolist() == single.table["bib_id"].tolist()
    assert out.summary_table.to_dict("list") == single.summary_table.to_dict("list")


@pytest.mark.parametrize(
    ("a", "b", "coherent"),
    [
        ("J. Pers. Soc. Psychol.", "Journal of Personality and Social Psychology", True),
        ("Am. Psychol.", "American Psychologist", True),
        ("Psychological Review", "Psychological Science", False),
        ("!!!", "Psychological Science", True),
        ("Psychologist American", "American Psychologist", False),
    ],
)
def test_journal_coherent(a: str, b: str, coherent: bool) -> None:
    assert ra._journal_coherent(a, b, None) is coherent


def test_adist() -> None:
    pairs = [("kitten", "sitting"), ("", "abc"), ("abc", "abc"), ("flaw", "lawn"), ("é", "e")]
    assert [ra._adist(a, b) for a, b in pairs] == [3, 3, 0, 2, 1]


def test_parse_match_authors_cells() -> None:
    frame = pd.DataFrame({"given": ["A", "B"], "family": ["Eagly", None]})
    assert ra._parse_match_authors(frame).family == ["Eagly", None]
    assert ra._parse_match_authors([{"given": "A"}]).family == [None]
    assert ra._parse_match_authors("Eagly, A; Wood, W").family == ["Eagly", "Wood"]
    assert ra._parse_match_authors("").family == []
    assert ra._parse_match_authors(None).family == []


def test_as_numeric() -> None:
    assert [ra._as_numeric(x) for x in [2014, " 2014 ", "2014a", None, "0x10", 1.5]] == [
        2014.0,
        2014.0,
        None,
        None,
        16.0,
        1.5,
    ]


def test_as_numeric_follows_r_string2real() -> None:
    # R's as.numeric(): C isspace() padding, ASCII digits only, C99 hex floats
    values = ["１９９０", "1990 ", " 2014", "٢٠١٤", "\f2018\v", "0x1p3", "0x1.f8p10"]
    assert [ra._as_numeric(x) for x in values] == [None, None, None, None, 2018.0, 8.0, 2016.0]
    assert [ra._as_numeric(x) for x in ["-0x10", "+0X7de", "1_000", "0x", "Inf", "NaN"]] == [
        -16.0,
        2014.0,
        None,
        None,
        float("inf"),
        None,
    ]


def test_incompatible_join_keys_error_like_dplyr() -> None:
    from metacheck.module import ModuleError
    from tests.mod_ref_accuracy.edits import ra_setcol

    # a character target_id (the cited bib_id of a 12.x citation) cannot be joined with
    # the integer bib_id (dplyr refuses)
    p = ra_setcol(ra_demo(), "xref", "target_id", ["3", "1", "1", None, "2"], "string")
    with pytest.raises(ModuleError, match="Can't join `x\\$bib_id` with `y\\$bib_id`"):
        pc.module_run(p, "ref_consistency")
    # so is a character text_id, even though every joined row has an NA text_id
    p = ra_setcol(ra_demo(), "xref", "text_id", ["4", "8", "17", "25", "25"], "string")
    with pytest.raises(ModuleError, match="Can't join `x\\$text_id` with `y\\$text_id`"):
        pc.module_run(p, "ref_consistency")
    # integer and double keys join
    p = ra_setcol(ra_demo(), "xref", "target_id", [3.0, 1.0, 1.0, None, 2.0], "float64")
    assert pc.module_run(p, "ref_consistency").traffic_light == "yellow"


def test_key_kind() -> None:
    from metacheck.modules.ref_consistency import _key_kind

    assert _key_kind(pd.Series([1, 2], dtype="Int64")) == "num"
    assert _key_kind(pd.Series([], dtype="string")) == "chr"  # vctrs checks empty keys too
    assert _key_kind(pd.Series([None, None], dtype="string")) == "chr"
    assert _key_kind(pd.Series([float("nan")])) == "unspecified"  # R's logical NA
    assert _key_kind(pd.Series([None, "b0"], dtype=object)) == "chr"
    assert _key_kind(pd.Series([None, 3], dtype=object)) == "num"
    assert _key_kind(pd.Series([True, None], dtype="boolean")) == "lgl"


def test_param_help_keeps_roxygen_line_breaks() -> None:
    # module_info() keeps the line breaks of a multi-line @param, as R does
    params = pc.module_info("ref_accuracy").params
    assert params["max_authors"].startswith(
        "how many of the leading authors to compare against the\nretrieved record."
    )
    assert "\n" not in params["paper"]


def test_help_text_matches_upstream_details() -> None:
    details = pc.module_info("ref_accuracy").details
    assert "A flagged reference is a *possible citation error*" in details
    assert "will need check" not in details


# -- empty paper lists (U79) --------------------------------------------------------


def test_ref_table_of_an_empty_paperlist() -> None:
    # metacheck's inner_join() stops: the empty tables have no paper_id or text_id
    from metacheck.papers.tables import ref_table

    refs = ref_table(pc.PaperList([]))
    assert len(refs) == 0
    assert refs.columns.tolist() == ["paper_id", "bib_id", "doi", "text"]
    # the same types as the references of a paper without references
    assert refs.dtypes.tolist() == ref_table(pc.paper()).dtypes.tolist()


def test_ref_consistency_empty_paperlist() -> None:
    mo = pc.module_run(pc.PaperList([]), "ref_consistency")
    assert mo.traffic_light == "na"
    assert mo.summary_table.columns.tolist() == [
        "paper_id",
        "n_bib",
        "n_xrefs",
        "n_missing",
        "n_extra",
        "n_matched",
        "n_unread",
    ]
    assert len(mo.summary_table) == 0
    assert len(mo.table) == 0


@pytest.mark.parametrize("name", ["ref_accuracy", "ref_consistency"])
def test_empty_paper(name: str) -> None:
    mo = pc.module_run(pc.paper(), name)
    assert mo.traffic_light == "na"
