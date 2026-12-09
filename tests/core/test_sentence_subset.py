"""sentence_subset(): a paper with only some of its sentences, searched without indexing again."""

from __future__ import annotations

import warnings
from pathlib import Path

import pandas as pd
import pytest

import metacheck as pc
from metacheck.core.doc import _derived, sentence_subset
from metacheck.core.scope import counting, trusted_scope
from metacheck.modules._repo_check import _repository_links
from metacheck.text.search import text_search

PAPERS = ["bibr12/preprint.json", "psychsci/0956797614527830.json", "debruine/debruine-fret.xml"]


def _read(path: Path) -> pc.Paper:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        paper = pc.read(path)
    assert isinstance(paper, pc.Paper)
    return paper


def _ids(paper: pc.Paper) -> list[int]:
    links = text_search(paper, ["osf[.]io", "github", "zenodo"])["text_id"].tolist()
    data = text_search(paper, "data")["text_id"].tolist()[:6]
    return list(dict.fromkeys(int(t) for t in [*links, *data]))


@pytest.mark.parametrize("name", PAPERS)
def test_the_subset_holds_the_rows_and_keeps_the_paper_raw(fixtures_dir: Path, name: str) -> None:
    paper = _read(fixtures_dir / name)
    ids = _ids(paper)
    sub = sentence_subset(paper, ids)
    assert sub is not None
    assert paper._raw_records("text") is not None  # the paper's table was not built
    full = _read(fixtures_dir / name).text
    want = full[full["text_id"].isin(ids)].reset_index(drop=True)
    got = sub.text.reset_index(drop=True)
    pd.testing.assert_frame_equal(got.loc[:, list(want.columns)], want)
    assert sub.paper_id == paper.paper_id
    assert sub.get("url") is not None


@pytest.mark.parametrize("name", PAPERS)
def test_in_a_trusted_scope_the_subset_is_searched_through_the_papers_doc(
    fixtures_dir: Path, name: str
) -> None:
    paper = _read(fixtures_dir / name)
    ids = _ids(paper)
    # outside a scope: a Doc of its own, as any DataFrame-backed paper
    plain = sentence_subset(paper, ids)
    assert plain is not None
    assert "doc" not in _derived(plain)
    want = {"search": text_search(plain, "data"), **_repository_links(plain)}
    with trusted_scope():
        text_search(paper, "data")
        with counting() as n:
            sub = sentence_subset(paper, ids)
            assert sub is not None
            got = {"search": text_search(sub, "data"), **_repository_links(sub)}
        assert n["doc_builds"] == 0
    assert list(got) == list(want)
    for k, w in want.items():
        pd.testing.assert_frame_equal(got[k], w)
    if name.startswith("bibr12"):
        assert sum(len(v) for k, v in got.items() if k != "search") > 0  # links found


def test_no_text_id_column_gives_none(fixtures_dir: Path) -> None:
    paper = _read(fixtures_dir / PAPERS[0])
    paper.text = paper.text.drop(columns="text_id")
    assert sentence_subset(paper, [1, 2]) is None
