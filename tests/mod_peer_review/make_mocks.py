"""Write the synthetic Crossref, Europe PMC and PubPeer recordings in tests/mod_peer_review/mocks.

The peer_review parity cases (parity/cases/mod_peer_review.yaml) and tests replay them
on both sides (R: httptest2::with_mock_dir(); Python: tests.httpmock.replay()). The file
names are httptest2's (tests/mod_peer_review/mock_names.R prints R's for a DOI).

    uv run python tests/mod_peer_review/make_mocks.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1]))

from metacheck.db._utils import default_email, url_encode
from metacheck.db.pubpeer import _URL as PUBPEER
from metacheck.db.pubpeer import _request_body
from tests.httpmock import mock_path

ROOT = HERE / "mocks"
WORKS = "https://api.crossref.org/works"
EPMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/"

# A: the eLife article of fixtures/formats/europepmc_cases.xml
DOI_A = "10.7554/elife.00001"
# B: a test paper whose reviews are on Web of Science, with Europe PMC's XML
DOI_B = "10.1234/Test.0001"
# C: Crossref does not answer (no recording), Europe PMC has no such article
DOI_C = "10.1234/nocrossref"


def write(req: httpx.Request, data: object, ext: str = ".json") -> None:
    f = ROOT / f"{mock_path(req)}{ext}"
    f.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        f.write_text(data, encoding="utf-8")
    else:
        f.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")


def reviews_of(doi: str) -> httpx.Request:
    forms = list(dict.fromkeys([doi, doi.lower(), doi.upper()]))
    return httpx.Request(
        "GET",
        WORKS,
        params={
            "filter": "type:peer-review,relation.type:is-review-of,"
            + ",".join(f"relation.object:{f}" for f in forms),
            "rows": 100,
            "mailto": default_email(),
        },
    )


def record_of(doi: str) -> httpx.Request:
    path = url_encode(doi, reserved=True).replace("%2F", "/")
    return httpx.Request("GET", f"{WORKS}/{path}", params={"mailto": default_email()})


def by_doi(dois: list[str]) -> httpx.Request:
    return httpx.Request(
        "GET",
        WORKS,
        params={
            "filter": "type:peer-review," + ",".join(f"doi:{d}" for d in dois),
            "rows": 100,
            "mailto": default_email(),
        },
    )


def epmc_search(doi: str) -> httpx.Request:
    return httpx.Request(
        "GET",
        EPMC + "search",
        params={"query": f'DOI:"{doi}"', "format": "json", "resultType": "lite"},
    )


def pubpeer(dois: list[str]) -> httpx.Request:
    return httpx.Request(
        "POST",
        PUBPEER,
        content=_request_body([d.lower() for d in dois]).encode("utf-8"),
        headers={"Content-Type": "application/json;charset=UTF-8"},
    )


def item(doi, kind, rnd, date, title=None, url=None, author=None, editor=None, of=None):
    it = {
        "DOI": doi,
        "type": "peer-review",
        "review": {"type": kind, "stage": "pre-publication", "revision-round": rnd},
        "issued": {"date-parts": [date]},
        "created": {"date-parts": [date]},
        "relation": {"is-review-of": [{"id-type": "doi", "id": of, "asserted-by": "subject"}]},
    }
    if title:
        it["title"] = [title]
    if url:
        it["resource"] = {"primary": {"URL": url}}
    if author:
        it["author"] = author
    if editor:
        it["editor"] = editor
    return it


def works(items):
    return {
        "status": "ok",
        "message-type": "work-list",
        "message": {"total-results": len(items), "items": items},
    }


def record(doi, reviews):
    return {
        "status": "ok",
        "message-type": "work",
        "message": {
            "DOI": doi.lower(),
            "type": "journal-article",
            "relation": {
                "has-review": [
                    {"id-type": "doi", "id": r, "asserted-by": "object"} for r in reviews
                ]
            },
        },
    }


def main() -> None:
    # A: Crossref registers the three documents the XML prints; PubPeer has comments
    a = [
        item(
            "10.7554/eLife.00001.sa0",
            "editor-report",
            None,
            [2023, 1, 13],
            title="Editor's evaluation: A test article",
            url="https://elifesciences.org/articles/00001#sa0",
            editor=[{"given": "Eddie", "family": "Editorson"}],
            of=DOI_A,
        ),
        item(
            "10.7554/eLife.00001.sa1",
            "editor-report",
            "1",
            [2022, 11, 2],
            title="Decision letter: A test article",
            url="https://elifesciences.org/articles/00001#sa1",
            of=DOI_A,
        ),
        item(
            "10.7554/eLife.00001.sa2",
            "author-comment",
            "1",
            [2022, 12, 1],
            title="Author response: A test article",
            url="https://elifesciences.org/articles/00001#sa2",
            of=DOI_A,
        ),
    ]
    write(reviews_of(DOI_A), works(a))
    write(record_of(DOI_A), record(DOI_A, [x["DOI"] for x in a]))
    write(
        pubpeer([DOI_A]),
        {
            "status": "good",
            "feedbacks": [
                {
                    "id": DOI_A,
                    "title": "A test article as Europe PMC writes it",
                    "total_comments": 3,
                    "url": "https://pubpeer.com/publications/ABC123",
                    "users": "Statcheck, A Person, Another Person",
                }
            ],
        },
    )

    # B: reviews on Web of Science, one listed only by the article's own record (in
    # capitals there), and their text in Europe PMC's XML
    wos = "https://www.webofscience.com/api/gateway/wos/peer-review/"
    b = [
        item(
            "10.1234/Test.0001.r1",
            "referee-report",
            "1",
            [2025, 1, 10],
            title="Review for: A test",
            url=wos + "10.1234/Test.0001.r1",
            author=[{"given": "Rita", "family": "Reviewer"}],
            of=DOI_B,
        ),
        item(
            "10.1234/Test.0001.r1b",
            "referee-report",
            "1",
            [2025, 1, 12],
            title="Review for: A test",
            url=wos + "10.1234/Test.0001.r1b",
            author=[{"name": "Anonymous"}],
            of=DOI_B,
        ),
        item(
            "10.1234/Test.0001.d1",
            "editor-report",
            "1",
            [2025, 1, 20],
            title="Decision letter for: A test",
            editor=[{"given": "Eddie", "family": "Editorson"}],
            of=DOI_B,
        ),
    ]
    write(reviews_of(DOI_B), works(b))
    write(
        record_of(DOI_B),
        record(DOI_B, ["10.1234/TEST.0001.R1", "10.1234/TEST.0001.R1B", "10.1234/TEST.0001.R2"]),
    )
    write(
        by_doi(["10.1234/test.0001.r2"]),
        works(
            [
                item(
                    "10.1234/Test.0001.r2",
                    "author-comment",
                    "revision 2",
                    [2025, 3, 1],
                    title="Author response for: A test",
                    url=wos + "10.1234/Test.0001.r2",
                    of=DOI_B.upper(),
                )
            ]
        ),
    )
    write(
        epmc_search(DOI_B),
        {
            "version": "6.9",
            "hitCount": 1,
            "resultList": {
                "result": [
                    {
                        "id": "PMC0000001",
                        "source": "PMC",
                        "pmcid": "PMC0000001",
                        "doi": DOI_B.lower(),
                        "title": "A test",
                    }
                ]
            },
        },
    )
    write(
        httpx.Request("GET", EPMC + "PMC0000001/fullTextXML"),
        (HERE / "epmc_PMC0000001.xml").read_text(encoding="utf-8"),
        ext=".xml",
    )
    write(pubpeer([DOI_B]), {"status": "good", "feedbacks": []})

    # C: Crossref does not answer (nothing recorded); Europe PMC does not have it
    write(epmc_search(DOI_C), {"version": "6.9", "hitCount": 0, "resultList": {"result": []}})
    write(pubpeer([DOI_C]), {"status": "good", "feedbacks": []})

    # a list of B and C: PubPeer is asked once
    write(pubpeer([DOI_B, DOI_C]), {"status": "good", "feedbacks": []})


if __name__ == "__main__":
    main()
