"""References without a row in the text table (U282).

A bibr export has no ``text_id`` for a reference that bibr could not match to the text.
``ref_table()`` keeps such a reference with a missing text, so its DOI is checked and its
citations are not reported as missing from the bibliography, and the reports say which
reference it is. ``ref_table()`` finds the texts by a lookup or by joins, whichever fits the
tables, and both give the same table.
"""

from __future__ import annotations

import random
import re
import warnings
from collections.abc import Sequence
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.module import module_run
from metacheck.papers import tables
from metacheck.papers.tables import paper_table, ref_table
from metacheck.report.blocks import ReportTable, _ref_shown
from metacheck.report.render import table_gfm
from tests.mod_ref_db.helpers import ref_paper, report_tbl, set_col
from tests.mod_ref_db.without_text import cites_replication, the_replication

RETRACTED = "10.1177/0956797614520714"
#: what the demo paper's bib table has of its third reference, the retracted one
DETAILS = (
    "Gino, Francesca; Wiltermuth, Scott S (2014). Evil Genius? How Dishonesty Can Lead to "
    f"Greater Creativity. Psychological Science. https://doi.org/{RETRACTED}"
)


def _without_text(paper: Any, *bib_ids: int) -> Any:
    """*paper* with no ``text_id`` for these references."""
    ids = paper["bib"]["bib_id"].tolist()
    text_ids = paper["bib"]["text_id"].tolist()
    return set_col(
        paper,
        "bib",
        "text_id",
        [None if b in bib_ids else t for b, t in zip(ids, text_ids, strict=True)],
    )


def _with_text_ids(
    bib: Sequence[int | None], text: Sequence[int | None], id: str = "synthetic"
) -> Any:
    """A paper with the texts "line 0", "line 1", ... and a reference per element of *bib*."""
    p = pc.test_paper([f"line {i}" for i in range(len(text))])
    p.paper_id = id
    p.bib = pd.DataFrame(
        {
            "bib_id": pd.array(range(1, len(bib) + 1), dtype="Int64"),
            "text_id": pd.array(list(bib), dtype="Int64"),
            "doi": pd.array([f"10.1/{i}" for i in range(1, len(bib) + 1)], dtype="string"),
        }
    )
    return set_col(p, "text", "text_id", text)


def _rows(table: pd.DataFrame, cols: Sequence[str] = ("bib_id", "text")) -> list[tuple[Any, ...]]:
    return [
        tuple(None if pd.isna(v) else v for v in row)
        for row in table.loc[:, list(cols)].itertuples(index=False, name=None)
    ]


def _ref_table(paper: Any) -> pd.DataFrame:
    """``ref_table(paper)``, after a check that the lookup and the joins give the same table."""
    with pytest.MonkeyPatch.context() as m:
        m.setattr(tables, "_ref_table_by_join", lambda *_: pytest.fail("the lookup was not used"))
        looked_up = ref_table(paper)
    with pytest.MonkeyPatch.context() as m:
        m.setattr(tables, "_ref_table_by_lookup", lambda *_: None)
        joined = ref_table(paper)
    # the same rows in the same order, and the same column types
    pd.testing.assert_frame_equal(looked_up, joined, check_exact=True)
    return looked_up


def _match(paper: Any, bib_id: Sequence[int], doi: Sequence[str | None]) -> Any:
    """*paper* with these matched DOIs."""
    paper["bib_match"] = pd.DataFrame(
        {"bib_id": pd.array(list(bib_id), "Int64"), "doi": pd.array(list(doi), "string")}
    )
    return paper


# -- ref_table() --------------------------------------------------------------------------

CASES = {
    "every reference has a text": ([2, 3], [1, 2, 3], [(1, "line 1"), (2, "line 2")]),
    "a reference without a text_id": (
        [2, None, 3],
        [1, 2, 3],
        [(1, "line 1"), (2, None), (3, "line 2")],
    ),
    "a text_id that is not in the text": ([9, 2], [1, 2, 3], [(1, None), (2, "line 1")]),
    "no reference has a text_id": ([None, None], [1, 2], [(1, None), (2, None)]),
    # a plain join matches NA with NA, and would give references 1 and 3 the text "line 0"
    "missing against missing": ([None, 2, None], [None, 2], [(1, None), (2, "line 1"), (3, None)]),
    "several rows in the text": (
        [2, None, 1],
        [1, 2, 2, 2],
        [(1, "line 1"), (1, "line 2"), (1, "line 3"), (2, None), (3, "line 0")],
    ),
    "two references in one row": (
        [1, 1],
        [1, 1],
        [(1, "line 0"), (1, "line 1"), (2, "line 0"), (2, "line 1")],
    ),
    "no row in the text": ([1, None], [], [(1, None), (2, None)]),
}


@pytest.mark.parametrize("name", CASES)
def test_ref_table_keeps_every_reference(name: str) -> None:
    bib, text, expected = CASES[name]
    table = _ref_table(_with_text_ids(bib, text))
    assert list(table.columns) == ["paper_id", "bib_id", "doi", "text"]
    assert _rows(table) == expected
    assert table["doi"].tolist() == [f"10.1/{b}" for b, _ in expected]
    assert all(t is pd.NA for t in table["text"][table["text"].isna()])


def test_ref_table_lookup_and_joins_agree_on_random_tables() -> None:
    rng = random.Random(281)
    for _ in range(150):
        papers = []
        for k in range(rng.choice([1, 1, 2])):
            bib = [rng.choice([None, 1, 2, 3, 4, 9]) for _ in range(rng.randint(1, 6))]
            text = [rng.choice([None, 1, 2, 3, 4]) for _ in range(rng.randint(0, 6))]
            p = _with_text_ids(bib, text, id=f"p{k}")
            if rng.random() < 0.4:
                ids = [rng.randint(1, 8) for _ in range(rng.randint(1, 4))]
                _match(p, ids, [f"10.2/{i}" for i in range(len(ids))])
            papers.append(p)
        paper = papers[0] if len(papers) == 1 else pc.PaperList(papers)
        # every reference is there, and no other
        refs = _ref_table(paper).loc[:, ["paper_id", "bib_id"]].drop_duplicates()
        bib = paper_table(paper, "bib", ["paper_id", "bib_id"])
        assert set(refs.itertuples(index=False)) == set(bib.itertuples(index=False))


def test_ref_table_paper_list() -> None:
    a = _with_text_ids([2, None], [None, 2], id="a")
    b = _with_text_ids([None, 1], [1, 2], id="b")
    table = _ref_table(pc.PaperList([b, a]))
    # each reference with the text of its own paper
    assert _rows(table, ["paper_id", "bib_id", "text"]) == [
        ("b", 1, None),
        ("b", 2, "line 0"),
        ("a", 1, "line 1"),
        ("a", 2, None),
    ]
    for one, pid in ((a, "a"), (b, "b")):
        part = table.loc[table["paper_id"] == pid].reset_index(drop=True)
        pd.testing.assert_frame_equal(ref_table(one), part, check_exact=True)


def test_ref_table_with_matched_dois() -> None:
    p = _match(_with_text_ids([2, None, 9], [1, 2, 2]), [2, 7], ["10.1/match", "10.1/stray"])
    # the match for a bib_id that is not in the reference list adds no reference, and the
    # two texts of reference 1 are in the order of the text
    assert _rows(_ref_table(p), ["bib_id", "doi", "text"]) == [
        (1, "10.1/1", "line 1"),
        (1, "10.1/1", "line 2"),
        (2, "10.1/match", None),
        (3, "10.1/3", None),
    ]


def test_ref_table_with_matches_that_have_no_doi() -> None:
    # the record of a book, say: the reference keeps the DOI in the reference list
    p = _match(_with_text_ids([1, None, 2], [1, 2]), [2, 3, 3], [None, "", "10.1/match"])
    assert _rows(_ref_table(p), ["bib_id", "doi"]) == [
        (1, "10.1/1"),
        (2, "10.1/2"),
        (3, "10.1/match"),
    ]
    # so a retraction that the paper cites is still found
    paper = _match(pc.demopaper(), [3], [None])
    assert module_run(paper, "ref_retraction").table["bib_id"].tolist() == [3]


def test_ref_table_with_the_same_doi_from_two_services() -> None:
    p = _match(_with_text_ids([1, 2], [1, 2]), [1, 1, 1], ["10.1/A", "10.1/a", "10.1/other"])
    assert _rows(_ref_table(p), ["bib_id", "doi"]) == [
        (1, "10.1/A"),
        (1, "10.1/other"),
        (2, "10.1/2"),
    ]


def test_ref_table_keeps_the_rows_of_a_reference_together() -> None:
    p = _with_text_ids([3, 1], [1, 2, 1, 3])
    p.bib = p.bib.assign(bib_id=pd.array([3, 1], dtype="Int64"))
    _match(p, [4, 3], ["10.1/stray", "10.1/match"])
    # with an inner merge, pandas gives the second text of reference 1 after reference 3
    assert _rows(_ref_table(p)) == [(1, "line 0"), (1, "line 2"), (3, "line 3")]


def test_ref_table_with_repeated_ids() -> None:
    # an ID that two references have says of neither which text is its own: as in metacheck,
    # each of them has the rows of both
    p = set_col(_with_text_ids([2, None, None], [1, 2]), "bib", "bib_id", [1, 1, 3])
    assert _rows(_ref_table(p), ["bib_id", "doi", "text"]) == [
        (1, "10.1/1", "line 1"),
        (1, "10.1/1", None),
        (1, "10.1/2", "line 1"),
        (1, "10.1/2", None),
        (3, "10.1/3", None),
    ]


def test_ref_table_with_an_untyped_text_id() -> None:
    p = _with_text_ids([1, 1], [1, 2])
    p.bib = pd.DataFrame({"bib_id": [1, 2], "text_id": [None, None], "doi": ["10.1/1", None]})
    assert _rows(ref_table(p), ["bib_id", "doi", "text"]) == [(1, "10.1/1", None), (2, None, None)]


def test_ref_table_of_a_paper_without_an_id() -> None:
    # a paper made by hand without an ID keeps the text of its references
    p = _with_text_ids([2, None], [None, 2])
    expected = _rows(ref_table(p))
    p.paper_id = None
    assert _rows(ref_table(p)) == expected == [(1, "line 1"), (2, None)]


def test_ref_table_still_needs_a_text_id_column() -> None:
    p = _with_text_ids([1, None], [1, 2])
    p.bib = p.bib.drop(columns="text_id")
    with pytest.raises(ValueError, match="Join columns in `x` must be present in the data"):
        ref_table(p)


# -- the reference checks -----------------------------------------------------------------


def _shown(report: Any) -> str:
    """A report as text, its tables as Markdown (as a reader of the report sees them)."""
    blocks = report if isinstance(report, list) else [report]
    return "\n".join(table_gfm(b) if isinstance(b, ReportTable) else str(b) for b in blocks)


def _says_nothing_missing(report: Any) -> bool:
    return re.search(r"<NA>|\b(NA|nan|None)\b", _shown(report)) is None


def test_ref_retraction_checks_a_reference_without_text() -> None:
    out = module_run(_without_text(pc.demopaper(), 3), "ref_retraction")
    assert out.table["bib_id"].tolist() == [3]
    assert out.table["text"].isna().all()
    assert out.table["retractionwatch"].tolist() == ["Retraction"]
    assert report_tbl(out)["table"]["Reference"].tolist() == [DETAILS]
    assert "We checked 5 references with DOIs." in out.report[0]
    assert _says_nothing_missing(out.report)


def test_ref_retraction_paper_list_with_a_reference_without_text() -> None:
    a, b = _without_text(pc.demopaper(), 3), pc.demopaper()
    a.paper_id, b.paper_id = "a", "b"
    out = module_run(pc.PaperList([a, b]), "ref_retraction")
    assert out.table["paper_id"].tolist() == ["a", "b"]
    assert out.table["text"].isna().tolist() == [True, False]
    assert out.summary_table["retractionwatch"].tolist() == [1, 1]
    assert report_tbl(out)["table"]["Reference"].tolist() == [DETAILS, out.table["text"][1]]


def test_ref_pubpeer_asks_about_a_reference_without_text(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[list[Any]] = []

    def comments(dois: list[Any]) -> pd.DataFrame:
        asked.append(dois)
        return pd.DataFrame(
            {
                "doi": pd.array(dois, dtype="string"),
                "total_comments": [1.0 if d == RETRACTED else 0.0 for d in dois],
                "url": pd.array(["https://pubpeer.com/x"] * len(dois), dtype="string"),
                "users": pd.array(["Someone"] * len(dois), dtype="string"),
            }
        )

    monkeypatch.setattr("metacheck.db.pubpeer.pubpeer_comments", comments)
    paper = _without_text(pc.demopaper(), 3)
    out = module_run(paper, "ref_pubpeer")
    # every DOI is asked about, and no missing one
    assert asked == [ref_table(pc.demopaper())["doi"].tolist()]
    assert all(isinstance(d, str) and d for d in asked[0])
    assert out.table["bib_id"].tolist() == [3]
    assert report_tbl(out)["table"]["Reference"].tolist() == [DETAILS]
    assert _says_nothing_missing(out.report)

    # a reference without text and without a DOI is not asked about
    asked.clear()
    module_run(_without_text(ref_paper(["10.1/a", None, ""]), 0, 1, 2), "ref_pubpeer")
    assert asked == [["10.1/a"]]


def test_ref_replication_checks_a_reference_without_text() -> None:
    out = module_run(_without_text(pc.demopaper(), 2), "ref_replication")
    assert out.table["bib_id"].tolist() == [2]
    (reference,) = report_tbl(out)["table"]["Reference"].tolist()
    assert reference.startswith(
        "Eagly, Alice H; Wood, Wendy (1999). The Origins of Sex Differences in Human Behavior: "
    )
    assert _says_nothing_missing(out.report)


def test_ref_replication_sees_a_cited_replication_without_text() -> None:
    # the paper cites the replication too: by its DOI, in a reference without text
    original, replication = "10.1037/0003-066x.54.6.408", "10.1177/1474704919852921"
    paper = _without_text(ref_paper([original, replication]), 1)
    assert module_run(paper, "ref_replication").traffic_light == "na"


def _replication_title() -> str:
    title = the_replication()["title"]
    assert isinstance(title, str) and len(title) > 40
    return title


@pytest.mark.parametrize("by", ["Zhang, Lingshan; Lee, Anthony J", "L. Zhang, A. J. Lee"])
def test_ref_replication_finds_a_cited_replication_by_its_title(by: str) -> None:
    # the replication is in the reference list without text and without a DOI
    title = _replication_title()
    out = module_run(cites_replication(title, by), "ref_replication")
    assert len(out.table) == 0
    assert out.traffic_light == "na"
    assert out.report == (
        "We checked 5 of 6 references; 1 had no DOI. We found no replications or reproductions "
        "in the FLoRA database to add for the originals you cited."
    )


def test_ref_replication_finds_a_title_that_runs_into_the_journal() -> None:
    title = _replication_title()
    start, rest = title.split(" for ", 1)
    paper = cites_replication(start, "Zhang, Lingshan", container=f"for {rest}")
    assert len(module_run(paper, "ref_replication").table) == 0
    # and only the start of the title is not enough
    paper = cites_replication(start, "Zhang, Lingshan")
    assert len(module_run(paper, "ref_replication").table) == 1


@pytest.mark.parametrize(
    ("title", "by"),
    [
        # another work with this title, and one with another title by this author
        (None, "Smith, Jane"),
        ("Sex differences", "Zhang, Lingshan"),
        (None, ""),
    ],
)
def test_ref_replication_still_lists_a_replication_that_is_not_cited(
    title: str | None, by: str
) -> None:
    paper = cites_replication(title or _replication_title(), by)
    out = module_run(paper, "ref_replication")
    assert out.table["bib_id"].tolist() == [2] * len(out.table)
    assert out.traffic_light == "info"


def test_ref_replication_compares_with_the_references_of_the_same_paper() -> None:
    a = cites_replication(_replication_title(), "Zhang, Lingshan")
    b = pc.demopaper()
    a.paper_id, b.paper_id = "a", "b"
    out = module_run(pc.PaperList([a, b]), "ref_replication")
    assert set(out.table["paper_id"]) == {"b"}


def test_ref_accuracy_names_a_reference_without_text(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *_a, **_k: False)
    out = module_run(_without_text(pc.demopaper(), 1, 4), "ref_accuracy")
    wrong, unchecked = (b.data for b in out.report if isinstance(b, ReportTable))
    assert wrong["Reference as printed"].tolist() == [
        "Lakens, Daniël (2018). Equivalence Testing for Psychological Research. "
        "Psychological Science."
    ]
    # not "Debruine, Lisa (2025). ... NA": this reference has no journal
    assert unchecked["Reference"].tolist() == [
        "Debruine, Lisa (2025). Faux: Simulation for Factorial Designs. "
        "https://doi.org/10.32614/10.5281/zenodo.2669586",
        out.table["text"][4],
    ]
    assert _says_nothing_missing(out.report)


def test_ref_accuracy_shows_no_na_for_a_reference_without_details(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *_a, **_k: False)
    paper = _without_text(pc.demopaper(), 4)
    bib = paper["bib"].copy()
    bib.loc[bib["bib_id"] == 4, bib.columns.difference(["paper_id", "bib_id"])] = pd.NA
    paper.bib = bib
    out = module_run(paper, "ref_accuracy")
    _, not_searched = (b.data for b in out.report if isinstance(b, ReportTable))
    # an empty cell, not "NA"
    assert not_searched["Reference as printed"].isna().tolist() == [True]


def test_ref_miscitation_checks_a_reference_without_text() -> None:
    db = pd.DataFrame({"doi": ["10.1/b"], "reftext": ["Reference B"], "warning": ["Misread."]})
    paper = _without_text(ref_paper(["10.1/a", "10.1/b"], cites=[[1]]), 1)
    out = module_run(paper, "ref_miscitation", db=db)
    assert out.table["bib_id"].tolist() == [1]
    assert out.report[0].startswith("We checked 2 references with DOIs.")
    assert "> Body sentence 1 cites 1." in out.report[1]


def test_ref_consistency_still_reports_a_citation_of_no_reference() -> None:
    paper = _without_text(ref_paper(["10.1/a", "10.1/b"], cites=[[0, 1], [7]]), 0)
    # 0.6.1.34+: ref_unlinked treats author-year citations as real citations (bare "7" without
    # a numbered bibliography is filtered as "not a citation")
    paper.xref["contents"] = pd.Series(["Alpha, 2018", "Beta, 2019", "Ghost, 2021"], dtype="string")
    out = module_run(paper, "ref_consistency")
    assert _rows(out.table, ["bib_id", "reference", "text"]) == [
        (7, None, "Body sentence 2 cites 7.")
    ]
    assert report_tbl(out)["table"]["reference or sentence"].tolist() == [
        "Body sentence 2 cites 7."
    ]


def test_ref_consistency_without_a_reference_list() -> None:
    # the reference list could not be read: a bib table without any column
    paper = pc.demopaper()
    paper.bib = pd.DataFrame()
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        out = module_run(paper, "ref_consistency")
    assert out.traffic_light == "na"


@pytest.mark.parametrize("module", ["ref_pubpeer", "ref_replication", "ref_retraction"])
def test_a_reference_with_two_matched_dois_is_counted_once(
    module: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_comments(dois: list[Any]) -> pd.DataFrame:
        n = len(dois)
        return pd.DataFrame(
            {
                "doi": pd.array(dois, dtype="string"),
                "total_comments": [0.0] * n,
                "url": pd.array([None] * n, dtype="string"),
                "users": pd.array([None] * n, dtype="string"),
            }
        )

    monkeypatch.setattr("metacheck.db.pubpeer.pubpeer_comments", no_comments)
    paper = _match(ref_paper(["10.1/a", None]), [0, 0], ["10.1/a", "10.1/b"])
    out = module_run(paper, module)
    assert out.report.startswith("We checked 1 of 2 references; 1 had no DOI. ")


def test_ref_pubpeer_counts_a_commented_reference_with_two_dois_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def comments(dois: list[Any]) -> pd.DataFrame:
        n = len(dois)
        return pd.DataFrame(
            {
                "doi": pd.array(dois, dtype="string"),
                "total_comments": [1.0] * n,
                "url": pd.array(["https://pubpeer.com/x"] * n, dtype="string"),
                "users": pd.array(["Someone"] * n, dtype="string"),
            }
        )

    monkeypatch.setattr("metacheck.db.pubpeer.pubpeer_comments", comments)
    paper = _match(ref_paper(["10.1/a", "10.1/c"]), [0, 0], ["10.1/a", "10.1/b"])
    out = module_run(paper, "ref_pubpeer")
    # both DOIs are listed, each with its link
    assert out.table["doi"].tolist() == ["10.1/a", "10.1/b", "10.1/c"]
    assert out.summary_text == "You cited 2 references with comments in PubPeer."


def test_a_reference_with_the_same_doi_from_two_services_is_listed_once() -> None:
    paper = _match(pc.demopaper(), [3, 3], [RETRACTED, RETRACTED])
    out = module_run(paper, "ref_retraction")
    assert out.table["bib_id"].tolist() == [3]
    assert out.summary_text == "You cited 1 article in the RetractionWatch database."
    out = module_run(out, "ref_summary")
    assert out.table["bib_id"].tolist() == [1, 2, 3, 4, 5]
    assert out.summary_text == "The reference checks gave information on 1 of 5 references"


def test_ref_summary_counts_a_reference_with_two_matched_dois_once() -> None:
    paper = _match(pc.demopaper(), [3, 3], [RETRACTED, "10.1/other"])
    out = module_run(paper, "ref_summary")
    assert len(out.table) == 6
    assert out.summary_text == "The reference checks gave information on 0 of 5 references"


def test_ref_summary_lists_a_reference_without_text() -> None:
    paper = _without_text(pc.demopaper(), 3)
    out = module_run(module_run(paper, "ref_retraction"), "ref_summary")
    assert out.table["bib_id"].tolist() == [1, 2, 3, 4, 5]
    assert out.table["text"].isna().tolist() == [False, False, True, False, False]
    assert out.summary_text == "The reference checks gave information on 1 of 5 references"
    shown = report_tbl(out)["table"]
    assert shown["Reference"].tolist()[2] == DETAILS
    assert shown["RW Type"].isna().tolist() == [True, True, False, True, True]
    assert _says_nothing_missing(out.report)


# -- how a report shows a reference without text ------------------------------------------


def _bib_paper() -> Any:
    p = _with_text_ids([None] * 6, [1])
    p.bib = p.bib.assign(
        doi=pd.array(["10.1/a", "https://doi.org/10.1/b", None, None, "10.1/e", None], "string"),
        authors=pd.array(["Smith, J.", "Smith, J.", "The Archive", None, "", None], "string"),
        year=pd.array([2016, None, 2015, 2014, None, None], "Int64"),
        title=pd.array(["A title?", "Another\n title.", None, None, None, None], "string"),
        container=pd.array(["Journal", None, None, "Book", None, None], "string"),
    )
    return p


def test_ref_shown_gives_what_the_bib_table_has() -> None:
    p = _bib_paper()
    refs = ref_table(p)
    shown = [
        "Smith, J. (2016). A title? Journal. https://doi.org/10.1/a",
        "Smith, J. Another title. https://doi.org/10.1/b",
        "The Archive (2015).",
        "(2014). Book.",
        "https://doi.org/10.1/e",
        None,
    ]
    out = _ref_shown(refs["text"], refs, p)
    assert [None if pd.isna(v) else v for v in out] == shown
    assert out.dtype == refs["text"].dtype
    # only a reference without text is changed, whatever the order and the index of the rows
    some = refs.iloc[[1, 2, 0]]
    text = pd.Series(["As printed", " ", None], index=some.index, dtype="string")
    pd.testing.assert_series_equal(
        _ref_shown(text, some, p),
        pd.Series(["As printed", shown[2], shown[0]], index=some.index, dtype="string"),
    )


def test_ref_shown_paper_list() -> None:
    # both papers have a reference 1 without text: each is shown by its own details
    a, b = _bib_paper(), _bib_paper()
    a.paper_id, b.paper_id = "a", "b"
    b.bib = b.bib.assign(authors=pd.array(["Jones, K."] * len(b.bib), dtype="string"))
    papers = pc.PaperList([a, b])
    refs = ref_table(papers)
    first = refs.loc[refs["bib_id"] == 1]
    assert _ref_shown(first["text"], first, papers).tolist() == [
        "Smith, J. (2016). A title? Journal. https://doi.org/10.1/a",
        "Jones, K. (2016). A title? Journal. https://doi.org/10.1/a",
    ]


def test_ref_shown_without_details() -> None:
    p = _bib_paper()
    refs = ref_table(p)
    # a table without the columns with the details
    p.bib = p.bib.loc[:, ["bib_id", "text_id", "doi"]]
    out = _ref_shown(refs["text"], refs, p)
    assert out.fillna("").tolist() == [
        "https://doi.org/10.1/a",
        "https://doi.org/10.1/b",
        "",
        "",
        "https://doi.org/10.1/e",
        "",
    ]
    # a bib_id that is not in the table, and one written as text
    ids = pd.DataFrame({"paper_id": [p.paper_id] * 2, "bib_id": ["99", "1"]})
    text = pd.Series([None, None], dtype="string")
    assert _ref_shown(text, ids, p).fillna("").tolist() == ["", "https://doi.org/10.1/a"]


def test_ref_shown_gives_the_matched_doi_of_a_reference_without_details() -> None:
    p = _match(_bib_paper(), [6, 4], [RETRACTED, "10.1/book"])
    refs = ref_table(p)
    shown = _ref_shown(refs["text"], refs, p).tolist()
    # its details say which reference it is; without any, the DOI does
    assert shown[3] == "(2014). Book."
    assert shown[5] == f"https://doi.org/{RETRACTED}"
    out = module_run(p, "ref_retraction")
    assert report_tbl(out)["table"]["Reference"].tolist() == [f"https://doi.org/{RETRACTED}"]
