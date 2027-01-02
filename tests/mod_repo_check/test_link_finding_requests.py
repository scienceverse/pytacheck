"""Deposits found through DataCite (port of metacheck's test-link-finding-requests.R, #786).

``datacite_related.json`` holds reduced answers of api.datacite.org/dois of 2026-12-20: the
identifiers, directions and titles of the actual records, among them a supplement that lists
several journal articles.
"""

from __future__ import annotations

import copy
import json
import warnings
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import httpx
import pandas as pd
import pytest

from metacheck import http, module_run
from metacheck import test_paper as make_test_paper
from metacheck.archives import dryad, handle, repo_kind
from metacheck.archives.datacite import (
    DataciteLookupWarning,
    _datacite_candidate,
    _datacite_key,
    _repo_lookup,
    _route_deposit_urls,
    _unknown_doi_mentions,
    datacite_related_deposits,
    unknown_doi_links,
)
from metacheck.archives.ownership import _own_text_context
from metacheck.db import crossref
from metacheck.io.read import _repair_links
from metacheck.papers.model import PaperList

RECORDS: dict[str, list[Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "datacite_related.json").read_text(encoding="utf-8")
)
CSIC = "10.20350/digitalcsic/13825"
CSIC_PAGE = "https://digital.csic.es/handle/10261/236117"
DRYAD_PAPER = "10.1111/1365-2664.13961"
NO_LINKS = pd.DataFrame(
    {"paper_id": pd.Series(dtype="string"), "repo_url": pd.Series(dtype="string")}
)

Answer = Callable[[str], httpx.Response]


@pytest.fixture(autouse=True)
def _forget_dois() -> Iterator[None]:
    repo_kind._DOI_CACHE.clear()
    yield
    repo_kind._DOI_CACHE.clear()


def paper(text: str | Sequence[str], doi: str | None = None, url: Sequence[str] = ()) -> Any:
    p = make_test_paper(text=text, url=url)  # type: ignore[arg-type]
    p.info["doi"] = pd.Series([doi], dtype="string")
    return p


def known_links(p: Any, *urls: str) -> pd.DataFrame:
    return pd.DataFrame({"paper_id": [p.paper_id] * len(urls), "repo_url": list(urls)})


def answer(data: Any, **more: Any) -> httpx.Response:
    return httpx.Response(200, json={"data": data, **more})


def datacite(monkeypatch: pytest.MonkeyPatch, reply: Answer) -> list[list[str]]:
    """Answer the DataCite searches with *reply*; returns the addresses asked for, per batch."""
    calls: list[list[str]] = []

    def batch_query(urls: Sequence[str], **_: Any) -> list[httpx.Response]:
        calls.append([unquote(u) for u in urls])
        return [reply(u) for u in calls[-1]]

    monkeypatch.setattr(http, "batch_query", batch_query)
    return calls


def registered(
    monkeypatch: pytest.MonkeyPatch,
    agency: Callable[[str], str] = lambda _: "DataCite",
    record: Callable[[str], dict[str, Any]] | None = None,
) -> dict[str, list[str]]:
    """Mock doi.org's agencies and DataCite's record of a DOI; returns the DOIs asked for."""
    asked: dict[str, list[str]] = {"agency": [], "record": []}

    def doi_ra(doi: Sequence[str]) -> pd.DataFrame:
        asked["agency"] += doi
        return pd.DataFrame({"doi": doi, "ra": [agency(d) for d in doi], "exists": True})

    def records(doi: Sequence[str]) -> list[dict[str, Any]]:
        asked["record"] += doi
        default = {"url": CSIC_PAGE, "resource_type": "Dataset", "in_datacite": True}
        return [{"doi": d, **(record(d) if record else default)} for d in doi]

    monkeypatch.setattr(crossref, "doi_ra", doi_ra)
    monkeypatch.setattr(repo_kind, "_repo_doi_records", records)
    return asked


def dryad_datasets(monkeypatch: pytest.MonkeyPatch, related: Callable[[str], str]) -> None:
    def info(urls: Any, *_: Any, **__: Any) -> pd.DataFrame:
        urls = list(urls["dryad_url"] if isinstance(urls, pd.DataFrame) else urls)
        return pd.DataFrame(
            {
                "dryad_url": urls,
                "doi": dryad._dryad_doi(urls),
                "related": [related(u) for u in urls],
                "files": [[{"path": "data.csv", "size": 10}] for _ in urls],
            }
        )

    monkeypatch.setattr(dryad, "dryad_info", info)


def test_a_line_break_after_a_hyphen_is_joined_only_in_a_4tu_uuid() -> None:
    broken = [
        "10.1371/jour- nal.pone.0176706",
        "10.5281/ze- nodo.10207005",
        "10.5061/dry- ad.0cfxp",
        "10.1016/j.bio- psych.2007.05.018",
    ]
    assert list(_repair_links(broken)) == broken
    assert list(_repair_links(["10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199"])) == [
        "10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199"
    ]


def test_unknown_doi_leaves_out_crossref_known_links_references_and_the_paper_itself(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = paper(
        [
            "Data https://doi.org/10.20350/digitalCSIC/13825. See 10.1177/0956797614520714, "
            "10.17605/osf.io/5tbm9, 10.1111/1365-2664.13890 and 10.1234/other.",
            "Reference 10.1234/reference.",
        ],
        "10.1111/1365-2664.13890",
        ["https://doi.org/10.20350/digitalCSIC/13825", "https://doi.org/10.1234/reference"],
    )
    p.text["section_id"] = pd.Series([1, 2], dtype="Int64")
    p["section"] = pd.DataFrame(
        {
            "section_id": [1, 2],
            "header": ["Data", "References"],
            "section_type": ["body", "references"],
        }
    )
    asked = registered(
        monkeypatch,
        agency=lambda d: "Crossref" if d.startswith("10.1177") else "DataCite",
        record=lambda d: {
            "url": CSIC_PAGE,
            "resource_type": "Dataset" if d == CSIC else "JournalArticle",
            "in_datacite": True,
        },
    )
    found = unknown_doi_links(p, ["https://osf.io/5tbm9"])
    assert set(asked["agency"]) == {CSIC, "10.1177/0956797614520714", "10.1234/other"}
    assert set(asked["record"]) == {CSIC, "10.1234/other"}
    assert found["doi"].tolist() == [CSIC]
    assert found["text_id"].tolist() == [1]
    assert found["href"].tolist() == [CSIC_PAGE]
    assert found["repo_type"].tolist() == ["registry"]


def test_repo_check_resolves_a_doi_with_its_paper_and_sentence_only_when_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    text = "Data are available at https://doi.org/10.20350/digitalCSIC/13825."
    p = paper(text)
    asked = registered(monkeypatch)
    assert len(module_run(p, "repo_check", references=False)["ownership"]) == 0
    assert asked["record"] == []
    mo = module_run(p, "repo_check", references=False, resolve_unknown_dois=True)
    assert asked["record"] == [CSIC]
    assert mo["ownership"]["source"].tolist() == ["text"]
    assert mo["ownership"]["context"].tolist() == [text]
    assert "DIGITAL.CSIC" in mo["summary_text"]
    assert len(mo["lookup_errors"]) == 0


def test_only_the_right_direction_on_the_doi_asked_for_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = paper("No deposit link.", "10.1038/s41586-020-2649-2")
    q = paper("The Dryad example.", f"https://doi.org/{DRYAD_PAPER}")
    s = paper("The Dataverse example.", "10.1111/1365-2664.14229")
    copy_ = paper("Another copy.", DRYAD_PAPER)

    def reply(url: str) -> httpx.Response:
        if "10.1038/s41586-020-2649-2" in url:
            # a relation that qualifies, to another DOI, must not rescue a record
            bad = copy.deepcopy(RECORDS["nature"])
            bad[0]["attributes"]["relatedIdentifiers"].append(
                RECORDS["dryad"][0]["attributes"]["relatedIdentifiers"][0]
            )
            return answer(bad)
        if "10.1111/1365-2664.14229" in url:
            return answer(RECORDS["unimi"])
        if "page[number]=2" not in url:
            return answer(RECORDS["nature"], meta={"totalPages": 2})
        unsupported, article = (copy.deepcopy(RECORDS["dryad"][0]) for _ in range(2))
        unsupported["id"] = "10.9999/no-repository"
        unsupported["attributes"]["url"] = "https://unrecognised.example/123"
        article["id"] = "10.5061/dryad.article"
        article["attributes"]["types"]["resourceTypeGeneral"] = "JournalArticle"
        return answer([*RECORDS["dryad"], unsupported, article])

    calls = datacite(monkeypatch, reply)
    found = datacite_related_deposits(PaperList([p, q, s, copy_]))
    assert [len(c) for c in calls] == [3, 1]
    assert DRYAD_PAPER in calls[1][0]
    assert len(found) == 3
    assert p.paper_id not in found["paper_id"].tolist()
    assert found["deposit_doi"].tolist().count("10.5061/dryad.0p2ngf20h") == 2
    assert set(found["relation"]) == {"IsCitedBy", "IsSupplementTo"}
    assert set(found["repo_type"]) == {"dryad", "dataverse"}


def test_a_reverse_link_is_judged_on_what_the_deposit_says(monkeypatch: pytest.MonkeyPatch) -> None:
    p = paper("No repository linked.", f"https://doi.org/{DRYAD_PAPER}")
    q = paper("Reused data.", "10.1111/1365-2745.13634")
    datacite(monkeypatch, lambda u: answer(RECORDS["dryad" if "13961" in u else "reuse"]))
    dryad_datasets(
        monkeypatch,
        lambda u: (
            f"primary_article:{DRYAD_PAPER}"
            if "0p2ngf20h" in u
            else "article:10.1111/1365-2745.13634 | primary_article:10.1111/1365-2745.13999"
        ),
    )
    mo = module_run(
        PaperList([p, q]), "repo_check", datacite_reverse=True, references=False, peek_zips=False
    )
    o = mo["ownership"].set_index("paper_id")
    assert o["source"].tolist() == ["datacite", "datacite"]
    assert all("DataCite (IsCitedBy)" in r for r in o["ownership_reason"])
    assert o.loc[p.paper_id, "ownership"] == "own_this"
    assert o.loc[q.paper_id, "ownership"] == "others_data"
    assert "another paper" in o.loc[q.paper_id, "ownership_reason"]
    assert mo["table"]["paper_id"].tolist() == [p.paper_id]
    assert all("7sqv9s4sh" in u for u in mo["table_not_checked"]["repo_url"])
    assert any("DataCite" in str(b) for b in mo["report"])


def test_a_reverse_link_alone_does_not_say_whose_deposit_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = paper("No repository linked.", DRYAD_PAPER)
    datacite(monkeypatch, lambda _: answer(RECORDS["dryad"]))
    monkeypatch.setattr(
        dryad,
        "dryad_info",
        lambda urls, *_, **__: pd.DataFrame({"dryad_url": list(urls), "error": "unavailable"}),
    )
    mo = module_run(p, "repo_check", datacite_reverse=True, references=False)
    assert mo["ownership"]["ownership"].tolist() == ["unconfirmed"]
    assert mo["ownership"]["ownership_group"].tolist() == ["unconfirmed"]
    assert mo["summary_table"]["repo_n"].tolist() == [0]
    assert len(mo["table"]) == 0
    assert mo["traffic_light"] == "na"
    assert "set aside" in mo["summary_text"]
    alone = module_run(
        p, "repo_check", datacite_reverse=True, references=False, check_ownership=False
    )
    assert alone["ownership"]["ownership"].tolist() == ["unconfirmed"]
    assert len(alone["table"]) == 0


def test_failures_are_told_also_without_deposits(monkeypatch: pytest.MonkeyPatch) -> None:
    p = paper("See 10.20350/digitalCSIC/13825.", DRYAD_PAPER)
    registered(
        monkeypatch,
        record=lambda _: {"url": None, "resource_type": None, "in_datacite": None},
    )
    skipping: list[bool] = []

    def reply(_: str) -> httpx.Response:
        skipping.append(http.skipping_api_limits())
        return httpx.Response(429)

    datacite(monkeypatch, reply)
    mo = module_run(
        p,
        "repo_check",
        references=False,
        resolve_unknown_dois=True,
        datacite_reverse=True,
        skip_on_api_limit=True,
    )
    assert skipping == [True]
    assert http.skipping_api_limits() is False
    assert list(mo["lookup_errors"].columns) == ["paper_id", "doi", "lookup", "repo_error"]
    assert set(mo["lookup_errors"]["lookup"]) == {"datacite_reverse", "resolve_unknown_dois"}
    assert "HTTP 429" in mo["summary_text"]
    assert any("no usable response" in str(b) for b in mo["report"])
    assert mo["summary_table"]["repo_n"].tolist() == [0]
    local = module_run(
        p, "repo_check", local_only=True, resolve_unknown_dois=True, datacite_reverse=True
    )
    assert "lookup_errors" not in local.extras
    assert skipping == [True]


def test_a_failed_second_page_keeps_the_first(monkeypatch: pytest.MonkeyPatch) -> None:
    p = paper("An article with no repository link.", DRYAD_PAPER)
    q = paper("A successful empty lookup.", "10.1038/s41586-020-2649-2")

    def reply(url: str) -> httpx.Response:
        if "page[number]=2" in url:
            return httpx.Response(503)
        if "10.1038/s41586-020-2649-2" in url:
            return answer([])
        return answer(RECORDS["dryad"], meta={"totalPages": 2})

    datacite(monkeypatch, reply)
    with pytest.warns(DataciteLookupWarning, match="page 2 HTTP 503"):
        found = datacite_related_deposits(p)
    assert found["deposit_doi"].tolist() == ["10.5061/dryad.0p2ngf20h"]
    links, errors = _repo_lookup(PaperList([p, q]), NO_LINKS, True, False)
    assert errors["paper_id"].tolist() == [p.paper_id]
    assert errors["doi"].tolist() == [DRYAD_PAPER]
    assert links is not None
    pd.testing.assert_frame_equal(links, found)


def test_known_links_and_own_dois_are_left_out_per_paper() -> None:
    a = paper("This paper.", CSIC, [f"https://doi.org/{CSIC}"])
    b = paper("We deposited the data here.", None, [f"https://doi.org/{CSIC}"])
    found = _unknown_doi_mentions(PaperList([a, b]), known_links(a, CSIC))
    assert [r["paper_id"] for r in found] == [b.paper_id]
    resolved = pd.DataFrame({"href": [CSIC_PAGE], "doi": [CSIC], "text_id": [1]})
    assert (
        _own_text_context(b, [CSIC_PAGE], resolved)["context"].tolist() == b.text["text"].tolist()
    )
    assert _own_text_context(a, [CSIC_PAGE])["context"].isna().all()


def test_a_deposit_linked_by_its_landing_page_comes_before_its_doi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hit = RECORDS["dryad"][0]
    page = hit["attributes"]["url"]
    a = paper(f"Data: {page}", DRYAD_PAPER)
    b = paper("No link.", DRYAD_PAPER)
    known = known_links(a, page)
    assert _unknown_doi_mentions(a, known) == []
    datacite(monkeypatch, lambda _: answer([hit]))
    links, errors = _repo_lookup(PaperList([a, b]), known, True, False)
    assert links is not None
    assert links["paper_id"].tolist() == [b.paper_id]
    assert links["deposit_doi"].tolist() == [hit["id"]]
    assert len(errors) == 0


def test_a_malformed_record_leaves_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    p = paper("No deposit link.", DRYAD_PAPER)
    bad = copy.deepcopy(RECORDS["dryad"][0])
    bad["attributes"]["relatedIdentifiers"] = "invalid"
    datacite(monkeypatch, lambda _: answer([*RECORDS["dryad"], bad]))
    links, errors = _repo_lookup(p, NO_LINKS, True, False)
    assert links is not None
    assert links["deposit_doi"].tolist() == [RECORDS["dryad"][0]["id"]]
    assert errors["paper_id"].tolist() == [p.paper_id]
    assert errors["doi"].tolist() == [DRYAD_PAPER]
    assert "page 1" in errors["repo_error"][0]


@pytest.mark.parametrize(
    ("n", "total", "incomplete"), [(0, 1, True), (1, 2, True), (1, 1, False), (0, 0, False)]
)
def test_an_answer_with_fewer_records_than_datacite_counts_is_told(
    monkeypatch: pytest.MonkeyPatch, n: int, total: int, incomplete: bool
) -> None:
    p = paper("No deposit link.", DRYAD_PAPER)
    data = RECORDS["dryad"][:n]
    datacite(monkeypatch, lambda _: answer(data, meta={"total": total, "totalPages": 1}))
    links, errors = _repo_lookup(p, NO_LINKS, True, False)
    assert links is not None
    assert links["deposit_doi"].tolist() == [r["id"] for r in data]
    assert errors["paper_id"].tolist() == [p.paper_id] * incomplete
    assert all("incomplete results after page 1" in e for e in errors["repo_error"])


def test_a_doi_that_begins_another_keeps_its_own_sentence() -> None:
    p = paper(
        ["Other data at 10.20350/digitalCSIC/138250.", "Data here at 10.20350/digitalCSIC/13825."]
    )
    resolved = pd.DataFrame({"href": [CSIC_PAGE], "doi": [CSIC], "text_id": [2]})
    context = _own_text_context(p, [CSIC_PAGE], resolved)["context"]
    assert context.tolist() == [p.text["text"].tolist()[1]]


def test_an_error_on_a_later_page_keeps_the_earlier_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def reply(url: str) -> httpx.Response:
        if "page[number]=2" in url:
            raise RuntimeError("network unavailable")
        return answer(RECORDS["dryad"], links={"next": "page 2"})

    datacite(monkeypatch, reply)
    with pytest.warns(DataciteLookupWarning, match="page 2 network unavailable"):
        found = datacite_related_deposits(paper("An article.", DRYAD_PAPER))
    assert found["deposit_doi"].tolist() == [RECORDS["dryad"][0]["id"]]


def test_a_known_record_is_not_looked_up_in_another_form() -> None:
    p = paper("See 10.5281/zenodo.13136174 and 10.6084/m9.figshare.18093368.v1.")
    known = [
        "https://zenodo.org/records/13136174",
        "https://figshare.com/articles/dataset/test/18093368",
    ]
    assert _unknown_doi_mentions(p, known) == []


def test_landing_pages_and_dois_are_the_same_record() -> None:
    known = [
        "https://dataverse.unimi.it/dataset.xhtml?persistentId=doi:10.13130/RD_UNIMI/5ZXGIV",
        "https://data.4tu.nl/articles/_/12345/1",
        "https://data.mendeley.com/datasets/example/1",
        "https://www.openicpsr.org/openicpsr/project/195681/version/V1",
        "https://CRAN.R-project.org/package=foo",
    ]
    dois = [
        "10.13130/rd_unimi/5zxgiv",
        "10.4121/12345.v1",
        "10.17632/example.1",
        "10.3886/E195681V1",
        "10.32614/CRAN.package.foo",
    ]
    assert _datacite_key(known) == _datacite_key(dois)
    assert _unknown_doi_mentions(paper(f"{known[0]} {' '.join(dois)}"), known) == []


def test_an_address_is_not_read_as_prose() -> None:
    urls = [
        "https://figshare.com/articles/code/my-github-repo/12345678",
        "https://doi.org/10.3886/E195681V1",
        "https://doi.org/10.32614/CRAN.package.foo",
        "https://github.com/me/myproject",
        "https://example.org/articles/code/my-github-repo/12345678",
    ]
    found = _route_deposit_urls(urls)
    assert found["address"].tolist() == urls[:4]
    assert found["repo_type"].tolist() == ["figshare", "icpsr", "cran", "github"]
    assert found["href"][0] == urls[0]


def test_a_finder_that_fails_leaves_the_other_repositories(monkeypatch: pytest.MonkeyPatch) -> None:
    def failed(_: Any) -> pd.DataFrame:
        raise RuntimeError("unavailable")

    monkeypatch.setattr(
        handle, "_repo_link_finders", lambda: {"failed": failed, "dryad": dryad.dryad_links}
    )
    with pytest.warns(DataciteLookupWarning, match="failed link finder"):
        found = _route_deposit_urls([RECORDS["dryad"][0]["attributes"]["url"]])
    assert found["repo_type"].tolist() == ["dryad"]


def test_a_paper_without_a_url_table_can_have_references() -> None:
    p = paper("See 10.20350/digitalCSIC/13825.")
    p["url"] = None
    p.section["section_type"] = "references"
    assert _unknown_doi_mentions(p) == []


def test_a_zenodo_deposit_and_its_versions_are_one(monkeypatch: pytest.MonkeyPatch) -> None:
    a = paper("We used the original version.", "10.5281/zenodo.24623275")
    b = paper("No repository linked.", "10.5281/zenodo.24623275")
    datacite(monkeypatch, lambda _: answer(RECORDS["zenodo"]))
    found = datacite_related_deposits(a)
    assert found["deposit_doi"].tolist() == ["10.5281/zenodo.24817536"]
    for url in (
        "https://zenodo.org/records/24602464",
        "https://doi.org/10.5281/zenodo.24602463",
    ):
        links, errors = _repo_lookup(PaperList([a, b]), known_links(a, url), True, False)
        assert len(errors) == 0
        assert links is not None
        assert links["paper_id"].tolist() == [b.paper_id]
        assert links["deposit_doi"].tolist() == found["deposit_doi"].tolist()


def test_a_known_dataverse_dataset_is_not_found_again(monkeypatch: pytest.MonkeyPatch) -> None:
    p = paper("Data are linked.", "10.1111/1365-2664.14229")
    known = known_links(
        p, "https://dataverse.unimi.it/dataset.xhtml?persistentId=doi:10.13130/RD_UNIMI/5ZXGIV"
    )
    datacite(monkeypatch, lambda _: answer(RECORDS["unimi"]))
    links, errors = _repo_lookup(p, known, True, False)
    assert links is not None
    assert len(links) == 0
    assert len(errors) == 0


def test_a_relation_can_name_a_doi_by_its_address() -> None:
    record = copy.deepcopy(RECORDS["dryad"][0])
    relation = {
        "relatedIdentifierType": "URL",
        "relatedIdentifier": f"https://doi.org/{DRYAD_PAPER}",
        "relationType": "IsCitedBy",
    }
    record["attributes"]["relatedIdentifiers"] = [relation]
    found = _datacite_candidate(record, DRYAD_PAPER)
    assert found is not None
    assert found["deposit_doi"] == record["id"]
    relation["relatedIdentifier"] = f"https://example.org/{DRYAD_PAPER}"
    assert _datacite_candidate(record, DRYAD_PAPER) is None


def test_a_paper_without_a_doi_is_told_apart_from_a_search_without_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    p = paper("No DOI.")
    got = module_run(p, "repo_check", references=False, datacite_reverse=True)
    assert "No valid paper DOI" in got["lookup_errors"]["repo_error"][0]
    assert got["lookup_errors"]["paper_id"].tolist() == [p.paper_id]
    p = paper("No DOI.", DRYAD_PAPER)
    datacite(monkeypatch, lambda _: answer([]))
    got = module_run(p, "repo_check", references=False, datacite_reverse=True)
    assert len(got["lookup_errors"]) == 0


def test_a_reverse_match_does_not_hide_the_link_of_a_second_paper(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    a = paper("No deposit linked.", "10.1111/1365-2745.13634")
    text = "We reused data from https://doi.org/10.5061/dryad.7sqv9s4sh."
    datacite(monkeypatch, lambda u: answer(RECORDS["reuse"] if "13634" in u else []))
    dryad_datasets(monkeypatch, lambda _: "primary_article:10.1111/1365-2745.13999")

    def run(b: Any) -> Any:
        return module_run(
            PaperList([a, b]),
            "repo_check",
            references=False,
            datacite_reverse=True,
            peek_zips=False,
        )

    result = run(paper(text, "10.1111/1365-2745.99999"))
    assert "1 linked deposit" in result["summary_text"]
    assert "set aside" in result["summary_text"]
    assert len(result["table"]) == 0
    b = paper(text, "10.1111/1365-2745.13999")
    result = run(b)
    assert result["table"]["paper_id"].tolist() == [b.paper_id]
    assert result["table_not_checked"]["paper_id"].tolist() == [a.paper_id]


def test_a_successful_lookup_does_not_warn(monkeypatch: pytest.MonkeyPatch) -> None:
    datacite(monkeypatch, lambda _: answer(RECORDS["dryad"]))
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert len(datacite_related_deposits(paper("No link.", DRYAD_PAPER))) == 1
