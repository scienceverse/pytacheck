"""File-sharing links in the reference list (metacheck #747) and Dryad / LDbase listings the host
could not give in full (the "listing incomplete" reason of ``partial_repos``)."""

from __future__ import annotations

import pandas as pd

from metacheck.archives.file_share import _file_share_cited_only
from metacheck.archives.ownership import _own_citations
from metacheck.modules import _repo_check as rc
from metacheck.papers.model import Paper


def _paper(sentence: str, target: bool = True) -> Paper:
    text = pd.DataFrame(
        {
            "text_id": pd.Series([1, 2], dtype="Int64"),
            "text": [sentence, "Smith, J. (2020). Data. https://drive.google.com/file/d/abc"],
        }
    )
    bib = pd.DataFrame({"bib_id": ["b1"], "text_id": pd.Series([2], dtype="Int64")})
    xref = {"xref_id": ["x1"], "text_id": pd.Series([1], dtype="Int64")}
    if target:
        xref |= {"xref_type": ["bib"], "target_id": ["b1"]}
    else:
        xref |= {"xref_type": ["bibr"], "xref_id": ["b1"]}
    return Paper("p1", text=text, bib=bib, xref=pd.DataFrame(xref))


def _links() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "paper_id": ["p1", "p1"],
            "href": ["https://drive.google.com/file/d/abc", "https://dropbox.com/s/x"],
            "text_id": pd.Series([2, 1], dtype="Int64"),
            "service": ["Google Drive", "Dropbox"],
        }
    )


def test_own_citations_reads_target_or_xref_id() -> None:
    assert _own_citations(_paper("See Smith (2020).")).to_dict("list") == {
        "bib_id": ["b1"],
        "text_id": [1],
    }
    assert _own_citations(_paper("See Smith (2020).", target=False))["bib_id"].tolist() == ["b1"]
    assert len(_own_citations(Paper("p0"))) == 0


def test_a_cited_source_is_not_the_papers_own_sharing() -> None:
    # the reference is only cited: its link is left out; a link in the text stays
    assert _file_share_cited_only(_paper("We reused the data of Smith (2020)."), _links()) == [
        True,
        False,
    ]


def test_a_reference_that_shares_the_papers_data_stays() -> None:
    p = _paper("Our data are publicly available (Smith, 2020).")
    assert _file_share_cited_only(p, _links()) == [False, False]


def test_a_paper_without_a_text_table_has_no_citing_sentence() -> None:
    # R: `citing` is empty, so a link in the reference list is cited only (metacheck #747)
    p = _paper("All data are on Google Drive (Smith, 2020).")
    no_text = Paper("p1", bib=p.bib, xref=p.xref)
    assert _file_share_cited_only(no_text, _links()) == [True, False]


def test_no_links() -> None:
    assert _file_share_cited_only(_paper("x"), _links().iloc[0:0]) == []


def test_incomplete_listings_are_noted() -> None:
    repos = rc.Repos(rc.empty_links())
    info = pd.DataFrame(
        {
            "dryad_url": ["https://doi.org/10.5061/dryad.a", "https://doi.org/10.5061/dryad.b"],
            "files_incomplete": pd.Series([True, False], dtype="boolean"),
        }
    )
    repos.note_incomplete(info, "dryad_url")
    repos.note_incomplete(pd.DataFrame({"dryad_url": ["x"]}), "dryad_url")
    assert repos.host_short_urls == ["https://doi.org/10.5061/dryad.a"]
