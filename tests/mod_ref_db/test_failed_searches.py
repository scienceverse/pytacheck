"""References whose DOI could not be searched for (#541), and PubPeer's dates and notices.

Ports the blocks "the reference checks say when the search for a DOI failed (#541)" and
"ref_pubpeer reports the date of the last comment and the notices" of metacheck's
``tests/testthat/test-module-ref.R`` (0.6.2.30).
"""

from __future__ import annotations

import warnings
from typing import Any

import pandas as pd
import pytest

import metacheck as pc
from metacheck.db import crossref, pubpeer
from metacheck.module import module_run
from metacheck.papers import tables

CHECKS = ["ref_retraction", "ref_pubpeer", "ref_replication", "ref_miscitation"]
SAID = (
    "For 2 references without a DOI, the search for the DOI in Crossref failed, so they were not "
    "checked."
)


def report(out: Any) -> str:
    parts = out.report if isinstance(out.report, list) else [out.report]
    return "\n".join(str(getattr(p, "data", p)) for p in parts)


class Services:
    """Crossref answers the DOI lookups, and refuses the searches or not."""

    search_error: str | None = "request failed"
    n_comments = 0

    def crossref_doi(self, doi: Any, **_k: Any) -> pd.DataFrame:
        return pd.DataFrame({"DOI": list(doi), "title": "A title", "error": None})

    def crossref_query(self, ref: pd.DataFrame, **_k: Any) -> pd.DataFrame:
        return pd.DataFrame({"DOI": [None] * len(ref), "error": [self.search_error] * len(ref)})

    def pubpeer_comments(self, doi: Any) -> pd.DataFrame:
        return pd.DataFrame(
            {"doi": list(doi), "total_comments": self.n_comments, "url": None, "users": None}
        )


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch) -> Services:
    s = Services()
    monkeypatch.setattr(crossref, "crossref_doi", s.crossref_doi)
    monkeypatch.setattr(crossref, "crossref_query", s.crossref_query)
    monkeypatch.setattr(pubpeer, "pubpeer_comments", s.pubpeer_comments)
    return s


def look_up(paper: Any) -> Any:
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        return crossref.add_bib_match(paper)


def demo_without_two_dois() -> Any:
    p = pc.demopaper()
    bib = p.bib.copy()
    bib.loc[bib.index[3:5], "doi"] = None
    p.bib = bib
    p.bib_match = None  # a match from before is kept when its lookup fails
    return p


def test_the_checks_say_when_a_search_failed(services: Services) -> None:
    p = demo_without_two_dois()
    failed = look_up(p)
    assert failed.bib_match.attrs["failed_bib_ids"] == p.bib["bib_id"].tolist()[3:5]
    for check in CHECKS:
        out = module_run(failed, check)
        assert SAID in out.summary_text, check
        assert SAID in report(out), check

    # also when something was found
    services.n_comments = 2
    out = module_run(failed, "ref_pubpeer")
    assert "You cited 3 references" in out.summary_text
    assert SAID in report(out)
    db = pd.DataFrame(
        {"doi": [p.bib["doi"].iat[0]], "reftext": "A reference", "warning": "A warning"}
    )
    out = module_run(failed, "ref_miscitation", db=db)
    assert f"commonly miscited paper among the references. {SAID}" in out.summary_text
    assert SAID in report(out)


def test_a_search_that_found_nothing_did_not_fail(services: Services) -> None:
    services.search_error = None
    worked = look_up(demo_without_two_dois())
    assert "failed_bib_ids" not in worked.bib_match.attrs
    for check in CHECKS:
        assert "failed" not in module_run(worked, check).summary_text, check


def test_no_reference_has_a_doi(services: Services) -> None:
    services.search_error = "offline"
    p = pc.demopaper()
    p.bib = p.bib.assign(doi=pd.Series([None] * len(p.bib), dtype="string"))
    p.bib_match = None
    out_paper = look_up(p)
    for check in CHECKS:
        text = module_run(out_paper, check).summary_text
        assert "For 5 references without a DOI" in text, check


def test_only_the_papers_whose_search_failed_count(services: Services) -> None:
    failed = look_up(demo_without_two_dois())
    services.search_error = None
    worked = look_up(demo_without_two_dois())
    worked.paper_id, failed.paper_id = "a", "b"
    out = module_run(pc.PaperList([worked, failed]), "ref_retraction")
    assert SAID in out.summary_text


def test_pubpeer_dates_and_notices(monkeypatch: pytest.MonkeyPatch) -> None:
    dois = ["10.1/a", "10.1/b", "10.1/c"]
    found = pd.DataFrame(
        {
            "doi": dois,
            "total_comments": [2, 3, 1],
            "users": ["someone", "Statcheck, someone", "someone"],
            "url": "https://pubpeer.com/x",
            "last_comment": ["2016-05-01", "2016-09-06", "2024-02-03"],
            "notices": [None, "Retracted", None],
        }
    )
    refs = pd.DataFrame(
        {"paper_id": "x", "bib_id": [1, 2, 3], "doi": dois, "text": ["A", "B", "C"]}
    )
    monkeypatch.setattr(tables, "ref_table", lambda _paper: refs.astype({"doi": "string"}))
    monkeypatch.setattr(pubpeer, "pubpeer_comments", lambda _doi: found)
    out = module_run(pc.test_paper("x"), "ref_pubpeer")
    assert out.traffic_light == "info"
    # the last comment on b can be Statcheck's, which is left out
    assert out.table["last_comment"].fillna("-").tolist() == ["2016-05-01", "-", "2024-02-03"]
    shown = out.report[1].data
    assert shown["Last Comment"].tolist() == ["2016-05-01", "", "2024-02-03"]
    assert shown["Notices"].tolist() == ["", "Retracted", ""]

    # no column with notices when no paper has one
    found["notices"] = None
    out = module_run(pc.test_paper("x"), "ref_pubpeer")
    assert "Notices" not in out.report[1].data.columns
