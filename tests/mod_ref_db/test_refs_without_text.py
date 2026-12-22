"""References without a row in the text table (U281).

A bibr export has no ``text_id`` for a reference that bibr could not match to the text.
``ref_table()`` keeps such a reference with a missing text. It finds the texts by a lookup or
by joins, whichever fits the tables, and both give the same table.
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.papers import tables
from metacheck.papers.tables import paper_table, ref_table
from tests.mod_ref_db.helpers import set_col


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


def test_ref_table_still_needs_a_text_id_column() -> None:
    p = _with_text_ids([1, None], [1, 2])
    p.bib = p.bib.drop(columns="text_id")
    with pytest.raises(ValueError, match="Join columns in `x` must be present in the data"):
        ref_table(p)
