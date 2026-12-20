"""Targeted tests for the 0.6.1.2 ref_accuracy rewrite (offline/mocked)."""

from __future__ import annotations

import pandas as pd
import pytest

import metacheck as pc
from metacheck.db import crossref as cr
from metacheck.db import semanticscholar as s2_db
from metacheck.modules import ref_accuracy as ra
from tests.mod_ref_accuracy.edits import ra_demo, ra_report_tables


@pytest.fixture(autouse=True)
def _offline_online(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("metacheck.utils.online", lambda *_a, **_k: False)


def _single_ref_paper(
    *,
    doi: str | None = None,
    title: str | None = "A Great Empirical Study of Human Memory",
    year: int | None = 2020,
    authors: str | None = "Smith, Alice; Jones, Bob",
    container: str | None = "Journal of Testing",
    bib_type: str | None = "article",
    text: str | None = None,
    match: dict | None = None,
    looked_up: bool = True,
) -> pc.Paper:
    ref_txt = (
        text
        if text is not None
        else f"{authors or ''} ({year or ''}). {title or ''}. {container or ''}. {doi or ''}"
    )
    p = pc.test_paper(["Intro.", ref_txt])
    p.paper_id = "synth"
    p.bib = pd.DataFrame(
        {
            "bib_id": pd.array([1], dtype="Int64"),
            "text_id": pd.array([2], dtype="Int64"),
            "doi": pd.array([doi], dtype="string"),
            "title": pd.array([title], dtype="string"),
            "year": pd.array([year], dtype="Int64"),
            "authors": pd.array([authors], dtype="string"),
            "container": pd.array([container], dtype="string"),
            "bib_type": pd.array([bib_type], dtype="string"),
        }
    )
    if match is not None:
        bm = pd.DataFrame(
            {
                "bib_id": pd.array([1], dtype="Int64"),
                "doi": pd.array([match.get("doi")], dtype="string"),
                "title": pd.array([match.get("title")], dtype="string"),
                "year": pd.array([match.get("year")], dtype="Int64"),
                "authors": [match.get("authors")],
                "container": pd.array([match.get("container")], dtype="string"),
                "bib_type": pd.array([match.get("bib_type")], dtype="string"),
                "score": [match.get("score", 95.0)],
                "service": pd.array([match.get("service", "crossref")], dtype="string"),
            }
        )
        bm.attrs["looked_up"] = looked_up
        if doi is not None and match.get("from_doi", True):
            bm.attrs["doi_bib_ids"] = [1]
        p.bib_match = bm
    elif looked_up:
        bm = pd.DataFrame(
            {
                "bib_id": pd.array([], dtype="Int64"),
                "doi": pd.array([], dtype="string"),
                "title": pd.array([], dtype="string"),
                "year": pd.array([], dtype="Int64"),
                "authors": pd.Series([], dtype=object),
                "container": pd.array([], dtype="string"),
                "bib_type": pd.array([], dtype="string"),
                "score": pd.Series([], dtype="float64"),
                "service": pd.array([], dtype="string"),
            }
        )
        bm.attrs["looked_up"] = True
        p.bib_match = bm
    return p


def test_doi_ra_and_csl_lookup_paths(monkeypatch: pytest.MonkeyPatch) -> None:
    # 1. Unregistered DOI -> tier == "unresolved" and flagged incoherent
    p_unres = _single_ref_paper(doi="10.9999/fake.doi")
    monkeypatch.setattr(
        cr,
        "doi_ra",
        lambda dois: pd.DataFrame(
            {
                "doi": pd.array(list(dois), dtype="string"),
                "ra": pd.array([None] * len(dois), dtype="string"),
                "exists": pd.array([False] * len(dois), dtype="boolean"),
            }
        ),
    )
    monkeypatch.setattr(cr, "crossref_query", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(cr, "datacite_query", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(s2_db, "semanticscholar_query", lambda *_a, **_k: pd.DataFrame())
    out = pc.module_run(p_unres, "ref_accuracy", semantic_scholar=False)
    assert out.table["tier"].iloc[0] == "unresolved"
    assert bool(out.table["incoherent"].iloc[0]) is True

    # 2. Registered with DataCite, doi_csl returns matching record -> tier == "provided", coherent
    p_dc = _single_ref_paper(doi="10.5281/zenodo.12345")
    monkeypatch.setattr(
        cr,
        "doi_ra",
        lambda dois: pd.DataFrame(
            {
                "doi": pd.array(list(dois), dtype="string"),
                "ra": pd.array(["DataCite"] * len(dois), dtype="string"),
                "exists": pd.array([True] * len(dois), dtype="boolean"),
            }
        ),
    )
    monkeypatch.setattr(
        cr,
        "doi_csl",
        lambda dois: pd.DataFrame(
            {
                "doi": pd.array(["10.5281/zenodo.12345"], dtype="string"),
                "title": pd.array(["A Great Empirical Study of Human Memory"], dtype="string"),
                "year": pd.array([2020], dtype="Int64"),
                "authors": [
                    pd.DataFrame({"given": ["Alice", "Bob"], "family": ["Smith", "Jones"]})
                ],
                "container": pd.array(["Journal of Testing"], dtype="string"),
                "bib_type": pd.array(["article"], dtype="string"),
            }
        ),
    )
    out_dc = pc.module_run(p_dc, "ref_accuracy")
    assert out_dc.table["tier"].iloc[0] == "provided"
    assert bool(out_dc.table["incoherent"].iloc[0]) is False
    assert out_dc.traffic_light == "green"

    # 3. Registered with mEDRA, doi_csl returns empty -> tier == "registered", not flagged
    monkeypatch.setattr(
        cr,
        "doi_ra",
        lambda dois: pd.DataFrame(
            {
                "doi": pd.array(list(dois), dtype="string"),
                "ra": pd.array(["mEDRA"] * len(dois), dtype="string"),
                "exists": pd.array([True] * len(dois), dtype="boolean"),
            }
        ),
    )
    monkeypatch.setattr(
        cr,
        "doi_csl",
        lambda dois: pd.DataFrame(
            {
                "doi": pd.array([None] * len(dois), dtype="string"),
                "title": pd.array([None] * len(dois), dtype="string"),
                "year": pd.array([None] * len(dois), dtype="Int64"),
                "authors": [None] * len(dois),
                "container": pd.array([None] * len(dois), dtype="string"),
                "bib_type": pd.array([None] * len(dois), dtype="string"),
            }
        ),
    )
    out_reg = pc.module_run(p_dc, "ref_accuracy")
    assert out_reg.table["tier"].iloc[0] == "registered"
    assert bool(out_reg.table["incoherent"].iloc[0]) is False


def test_title_search_cascade_and_semantic_scholar_flag(monkeypatch: pytest.MonkeyPatch) -> None:
    p = _single_ref_paper(doi=None, looked_up=True)

    # Not found in Crossref or DataCite, semantic_scholar=False -> search_failed (not not_found)
    monkeypatch.setattr(cr, "crossref_query", lambda *_a, **_k: pd.DataFrame())
    monkeypatch.setattr(cr, "datacite_query", lambda *_a, **_k: pd.DataFrame())
    out_skip = pc.module_run(p, "ref_accuracy", semantic_scholar=False)
    assert bool(out_skip.table["search_failed"].iloc[0]) is True
    assert bool(out_skip.table["not_found"].iloc[0]) is False

    # Found in DataCite with agreeing metadata -> doi_suggested
    monkeypatch.setattr(
        cr,
        "datacite_query",
        lambda *_a, **_k: pd.DataFrame(
            {
                "query": pd.array([1], dtype="Int64"),
                "doi": pd.array(["10.5281/zenodo.999"], dtype="string"),
                "title": pd.array(["A Great Empirical Study of Human Memory"], dtype="string"),
                "year": pd.array([2020], dtype="Int64"),
                "authors": pd.array(["Smith, Alice; Jones, Bob"], dtype="string"),
                "container": pd.array(["Journal of Testing"], dtype="string"),
                "type": pd.array(["JournalArticle"], dtype="string"),
                "error": pd.array([False], dtype="boolean"),
            }
        ),
    )
    out_found = pc.module_run(p, "ref_accuracy", semantic_scholar=False)
    assert bool(out_found.table["doi_suggested"].iloc[0]) is True
    assert out_found.table["doi.match"].iloc[0] == "10.5281/zenodo.999"


def test_year_source_online_date_and_created_note(monkeypatch: pytest.MonkeyPatch) -> None:
    p = _single_ref_paper(
        doi="10.1000/yrtest",
        year=2018,
        match={
            "doi": "10.1000/yrtest",
            "title": "A Great Empirical Study of Human Memory",
            "year": 2020,
            "authors": [{"given": "Alice", "family": "Smith"}, {"given": "Bob", "family": "Jones"}],
            "container": "Journal of Testing",
            "bib_type": "article",
        },
    )

    # 1. Crossref published-online is 2018 -> clears year_mismatch completely
    monkeypatch.setattr(
        cr,
        "crossref_doi",
        lambda dois, **_k: pd.DataFrame(
            {
                "DOI": pd.array(list(dois), dtype="string"),
                "published-online": pd.array(["2018-05-01"], dtype="string"),
                "published-print": pd.array(["2020-01-01"], dtype="string"),
                "issued": pd.array(["2020-01-01"], dtype="string"),
                "posted": pd.array([None], dtype="string"),
                "created": pd.array(["2018-04-01"], dtype="string"),
                "accepted": pd.array([None], dtype="string"),
                "approved": pd.array([None], dtype="string"),
            }
        ),
    )
    out_pub = pc.module_run(p, "ref_accuracy")
    assert bool(out_pub.table["year_mismatch"].iloc[0]) is False
    assert pd.isna(out_pub.table["year_note"].iloc[0])

    # 2. Only created date is 2018 (within year_tolerance + 1 of 2020) -> year_note, not mismatch
    monkeypatch.setattr(
        cr,
        "crossref_doi",
        lambda dois, **_k: pd.DataFrame(
            {
                "DOI": pd.array(list(dois), dtype="string"),
                "published-online": pd.array([None], dtype="string"),
                "published-print": pd.array(["2020-01-01"], dtype="string"),
                "issued": pd.array(["2020-01-01"], dtype="string"),
                "posted": pd.array([None], dtype="string"),
                "created": pd.array(["2018-04-01"], dtype="string"),
                "accepted": pd.array([None], dtype="string"),
                "approved": pd.array([None], dtype="string"),
            }
        ),
    )
    out_note = pc.module_run(p, "ref_accuracy")
    assert bool(out_note.table["year_mismatch"].iloc[0]) is False
    assert "DOI's creation (2018)" in str(out_note.table["year_note"].iloc[0])


def test_spelling_variants_and_author_features() -> None:
    # British vs American spelling in title is accepted
    p_uk = _single_ref_paper(
        doi="10.1000/uk",
        title="The colour of human behaviour in cognitive modelling",
        authors="Mueller, H. et al.",
        match={
            "doi": "10.1000/uk",
            "title": "The color of human behavior in cognitive modeling",
            "year": 2020,
            "authors": [
                {"given": "Hans", "family": "Müller"},
                {"given": "Anna", "family": "Schmidt"},
                {"given": "Karl", "family": "Weber"},
            ],
            "container": "Journal of Testing",
            "bib_type": "article",
        },
    )
    out_uk = pc.module_run(p_uk, "ref_accuracy")
    assert bool(out_uk.table["title_mismatch"].iloc[0]) is False
    assert bool(out_uk.table["author_mismatch"].iloc[0]) is False
    assert bool(out_uk.table["incoherent"].iloc[0]) is False

    # Swapped given/family name produces name_note rather than author_mismatch
    p_swap = _single_ref_paper(
        doi="10.1000/swap",
        authors="Alice, Smith; Jones, Bob",
        match={
            "doi": "10.1000/swap",
            "title": "A Great Empirical Study of Human Memory",
            "year": 2020,
            "authors": [{"given": "Alice", "family": "Smith"}, {"given": "Bob", "family": "Jones"}],
            "container": "Journal of Testing",
            "bib_type": "article",
        },
    )
    out_swap = pc.module_run(p_swap, "ref_accuracy")
    assert bool(out_swap.table["author_mismatch"].iloc[0]) is False
    assert "swapped" in str(out_swap.table["name_note"].iloc[0])


def test_books_not_flagged_without_doi_and_pdf_reading_problems() -> None:
    # Book without DOI is not flagged even when Crossref match has different year/authors
    p_book = _single_ref_paper(
        doi=None,
        title="Statistical Rethinking: A Bayesian Course",
        year=2020,
        authors="McElreath, Richard",
        container="CRC Press",
        bib_type="book",
        match={
            "doi": "10.1000/bookrev",
            "title": "Statistical Rethinking: A Bayesian Course",
            "year": 2016,
            "authors": [{"given": "Someone", "family": "Reviewer"}],
            "container": "Journal of Reviews",
            "bib_type": "article",
            "score": 95.0,
            "from_doi": False,
        },
    )
    out_book = pc.module_run(p_book, "ref_accuracy", semantic_scholar=False)
    assert bool(out_book.table["incoherent"].iloc[0]) is False
    assert bool(out_book.table["doi_suggested"].iloc[0]) is False

    # Bare DOI fragment read from PDF without title/authors/year -> tier == "unreadable"
    p_frag = _single_ref_paper(
        doi="10.1000/onlydoi",
        title=None,
        year=None,
        authors=None,
        container=None,
        text="https://doi.org/10.1000/onlydoi",
        looked_up=True,
    )
    out_frag = pc.module_run(p_frag, "ref_accuracy", semantic_scholar=False)
    assert out_frag.table["tier"].iloc[0] == "unreadable"
    assert out_frag.summary_table["unreadable"].tolist() == [1]


def test_html_word_and_letter_diffs_escape_html() -> None:
    paper = ra_demo(
        [
            ("bib", 2, "title", "The <Origins> of Sex Differences in Animal Behavior"),
            ("bib", 2, "container", "American <Psychologist> Review"),
        ]
    )
    out = pc.module_run(paper, "ref_accuracy")
    tbl = ra_report_tables(out)[0]
    diff_cell = tbl["Printed → record"].iloc[0]
    assert "&lt;Origins&gt;" in diff_cell
    assert "<del style=" in diff_cell
    assert "<ins style=" in diff_cell
    assert "<Origins>" not in diff_cell
    assert ra._uk_us_word("behaviour") == "behavior"
    assert ra._uk_us_word("modelling") == "modeling"


def test_fallback_service_errors_set_search_failed_not_not_found(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """DataCite and Semantic Scholar nullable-boolean error=True must mark search_failed, not not_found."""
    from metacheck.db import semanticscholar as s2

    p = _single_ref_paper(doi=None, looked_up=True)
    empty_cr = pd.DataFrame(
        {
            "ref": pd.array([], dtype="string"),
            "DOI": pd.array([], dtype="string"),
            "title": pd.array([], dtype="string"),
            "score": pd.array([], dtype="float64"),
            "author": pd.Series([], dtype="object"),
            "year": pd.array([], dtype="Int64"),
            "type": pd.array([], dtype="string"),
            "container-title": pd.array([], dtype="string"),
            "error": pd.array([], dtype="string"),
        }
    )
    empty_dc = pd.DataFrame(
        {
            "query": pd.array([], dtype="Int64"),
            "doi": pd.array([], dtype="string"),
            "title": pd.array([], dtype="string"),
            "year": pd.array([], dtype="Int64"),
            "authors": pd.array([], dtype="string"),
            "container": pd.array([], dtype="string"),
            "type": pd.array([], dtype="string"),
            "error": pd.array([], dtype="boolean"),
        }
    )
    err_dc = pd.DataFrame(
        {
            "query": pd.array([1], dtype="Int64"),
            "doi": pd.array([None], dtype="string"),
            "title": pd.array([None], dtype="string"),
            "year": pd.array([None], dtype="Int64"),
            "authors": pd.array([None], dtype="string"),
            "container": pd.array([None], dtype="string"),
            "type": pd.array([None], dtype="string"),
            "error": pd.array([True], dtype="boolean"),
        }
    )
    empty_s2 = pd.DataFrame(
        {
            "query": pd.array([], dtype="Int64"),
            "doi": pd.array([], dtype="string"),
            "title": pd.array([], dtype="string"),
            "year": pd.array([], dtype="Int64"),
            "authors": pd.array([], dtype="string"),
            "venue": pd.array([], dtype="string"),
            "type": pd.array([], dtype="string"),
            "url": pd.array([], dtype="string"),
            "error": pd.array([], dtype="boolean"),
        }
    )
    err_s2 = pd.DataFrame(
        {
            "query": pd.array([1], dtype="Int64"),
            "doi": pd.array([None], dtype="string"),
            "title": pd.array([None], dtype="string"),
            "year": pd.array([None], dtype="Int64"),
            "authors": pd.array([None], dtype="string"),
            "venue": pd.array([None], dtype="string"),
            "type": pd.array([None], dtype="string"),
            "url": pd.array([None], dtype="string"),
            "error": pd.array([True], dtype="boolean"),
        }
    )

    monkeypatch.setattr(cr, "crossref_query", lambda *_a, **_k: empty_cr)

    # 1. DataCite fails with nullable-boolean True, S2 succeeds empty
    monkeypatch.setattr(cr, "datacite_query", lambda *_a, **_k: err_dc)
    monkeypatch.setattr(s2, "semanticscholar_query", lambda *_a, **_k: empty_s2)
    out_dc = pc.module_run(p, "ref_accuracy", semantic_scholar=True)
    assert bool(out_dc.table["search_failed"].iloc[0]) is True
    assert bool(out_dc.table["not_found"].iloc[0]) is False

    # 2. DataCite succeeds empty, S2 fails with nullable-boolean True
    monkeypatch.setattr(cr, "datacite_query", lambda *_a, **_k: empty_dc)
    monkeypatch.setattr(s2, "semanticscholar_query", lambda *_a, **_k: err_s2)
    out_s2 = pc.module_run(p, "ref_accuracy", semantic_scholar=True)
    assert bool(out_s2.table["search_failed"].iloc[0]) is True
    assert bool(out_s2.table["not_found"].iloc[0]) is False


def test_sparse_bibliography_and_duplicate_match_score_ranking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from metacheck import utils

    monkeypatch.setattr(utils, "online", lambda *a, **k: False)

    # 1. Sparse bibliography missing title/year/authors/container does not raise KeyError
    sparse = pc.test_paper(
        ["Body.", "Smith, A. (2020). A study about sparse references. Journal of Testing."]
    )
    sparse.bib = pd.DataFrame(
        {
            "bib_id": pd.array([1], dtype="Int64"),
            "text_id": pd.array([2], dtype="Int64"),
            "doi": pd.array(["10.1000/sparse"], dtype="string"),
        }
    )
    out_sparse = pc.module_run(sparse, "ref_accuracy")
    assert out_sparse.table["tier"].tolist() == ["unreadable"]
    assert "Only the DOI was read" in str(out_sparse.table["read_problem"].iloc[0])

    # 2. Higher-scoring OpenAlex match beats lower-scoring Crossref match
    p_conflict = _single_ref_paper(
        doi="10.1000/real",
        title="Exact Study Title",
        year=2020,
        authors="Smith, Alice",
        container="Journal of Testing",
    )
    p_conflict.bib_match = pd.DataFrame(
        [
            {
                "paper_id": p_conflict.paper_id,
                "bib_id": 1,
                "service": "crossref",
                "score": 0.10,
                "doi": "10.1000/wrong",
                "title": "Completely Different Wrong Paper",
                "year": 1995,
                "authors": [{"family": "Wrong"}],
                "container": "Wrong Journal",
                "bib_type": "article",
            },
            {
                "paper_id": p_conflict.paper_id,
                "bib_id": 1,
                "service": "openalex",
                "score": 0.99,
                "doi": "10.1000/real",
                "title": "Exact Study Title",
                "year": 2020,
                "authors": [{"family": "Smith", "given": "Alice"}],
                "container": "Journal of Testing",
                "bib_type": "article",
            },
        ]
    )
    out_conflict = pc.module_run(p_conflict, "ref_accuracy")
    assert out_conflict.traffic_light == "green"
    assert bool(out_conflict.table["incoherent"].iloc[0]) is False
    assert out_conflict.table["doi.match"].iloc[0] == "10.1000/real"

    # 3. Tied scores break in favour of Crossref
    p_tie = _single_ref_paper(
        doi="10.1000/real",
        title="Exact Study Title",
        year=2020,
        authors="Smith, Alice",
        container="Journal of Testing",
    )
    p_tie.bib_match = pd.DataFrame(
        [
            {
                "paper_id": p_tie.paper_id,
                "bib_id": 1,
                "service": "openalex",
                "score": 0.95,
                "doi": "10.1000/oa",
                "title": "Exact Study Title",
                "year": 2020,
                "authors": [{"family": "Smith", "given": "Alice"}],
                "container": "Journal of Testing",
                "bib_type": "article",
            },
            {
                "paper_id": p_tie.paper_id,
                "bib_id": 1,
                "service": "crossref",
                "score": 0.95,
                "doi": "10.1000/real",
                "title": "Exact Study Title",
                "year": 2020,
                "authors": [{"family": "Smith", "given": "Alice"}],
                "container": "Journal of Testing",
                "bib_type": "article",
            },
        ]
    )
    out_tie = pc.module_run(p_tie, "ref_accuracy")
    assert out_tie.table["doi.match"].iloc[0] == "10.1000/real"
