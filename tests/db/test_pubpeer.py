"""Port of metacheck tests/testthat/test-db-pubpeer.R."""

from __future__ import annotations

from contextlib import nullcontext
from typing import Any

import httpx
import pandas as pd
import pytest
import respx

from metacheck.db.pubpeer import _request_body, pubpeer_comments

COLUMNS = ["doi", "total_comments", "url", "users", "last_comment", "notices"]


def test_request_body_matches_jsonlite() -> None:
    # I(): a single DOI is sent as an array too (auto_unbox sent a string, U14)
    assert _request_body([]) == '{"dois":[]}'
    assert _request_body(["10.1/a"]) == '{"dois":["10.1/a"]}'
    assert _request_body(["10.1/a", "10.1/b"]) == '{"dois":["10.1/a","10.1/b"]}'


def test_defaults(apis) -> None:
    # both with comments
    doi = ["10.1038/s41598-025-24662-9", "10.1177/0146167211398138"]
    pp = pubpeer_comments(doi)
    assert pp["doi"].tolist() == doi
    assert pp["total_comments"].iat[0] >= 16

    # one with comments
    doi = ["10.1038/s41598-025-24662-9", "10.1016/j.tics.2006.06.010"]
    pp = pubpeer_comments(doi)
    assert pp["doi"].tolist() == doi
    assert pp["total_comments"].iat[1] == 0

    # none with comments
    pp = pubpeer_comments(["10.1016/j.tics.2006.06.010"])
    assert pp["doi"].tolist() == ["10.1016/j.tics.2006.06.010"]
    assert pp["total_comments"].iat[0] == 0

    # invalid DOI
    pp = pubpeer_comments(["nope/hasd"])
    assert pp["doi"].tolist() == ["nope/hasd"]
    assert pp["total_comments"].iat[0] == 0

    # one NA
    pp = pubpeer_comments(["10.1038/s41598-025-24662-9", None])
    assert pp["doi"].tolist()[0] == "10.1038/s41598-025-24662-9"
    assert pd.isna(pp["doi"].iat[1])
    assert pd.isna(pp["url"].iat[1])
    assert pp["total_comments"].iat[1] == 0

    # empty doi: an empty table, no request (U14: R's request fails, NULL)
    empty = pubpeer_comments([])
    assert list(empty.columns) == COLUMNS and len(empty) == 0


@pytest.mark.parametrize("session", [False, True])
def test_last_comment_and_notices(session: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    # metacheck 0.6.2.30: the date of the last comment, and each kind of notice once
    from metacheck import http

    retracted = {"type": "RETRACTED", "content": {"type": "Retracted"}}
    feedbacks: list[dict[str, Any]] = [
        {
            "id": "10.1/a",
            "total_comments": 3,
            "url": "u",
            "users": "a",
            "last_commented_at": "2023-07-07 11:32:05",
            "updates": [retracted, retracted, {"type": "EXPRESSION OF CONCERN"}],
        },
        {"id": "10.1/b", "total_comments": 1, "url": "v", "users": "b", "updates": []},
    ]
    answer = {"feedbacks": feedbacks}
    if session:
        monkeypatch.setattr(http, "_is_real_transport", lambda _url: True)
    with respx.mock() as router:
        router.post(host="pubpeer.com").mock(
            side_effect=lambda _r: httpx.Response(200, json=answer)
        )
        with http._request_session() if session else nullcontext():
            pp = pubpeer_comments(["10.1/a", "10.1/b", "10.1/c"])
        answer["feedbacks"] = []
        none = pubpeer_comments("10.1/a")
    assert list(pp.columns) == COLUMNS
    assert pp["total_comments"].tolist() == [3, 1, 0]
    assert pp["last_comment"].fillna("-").tolist() == ["2023-07-07", "-", "-"]
    assert pp["notices"].fillna("-").tolist() == ["Retracted, Expression of concern", "-", "-"]
    # the same columns when no paper has comments
    assert list(none.columns) == COLUMNS


def test_case_insensitive_join_keeps_input_case() -> None:
    body = {
        "feedbacks": [
            {
                "id": "10.1/abc",
                "total_comments": 3,
                "url": "https://pubpeer.com/p/1",
                "users": [" Ann ", "Bob"],
            }
        ]
    }
    with respx.mock() as router:
        route = router.post("https://pubpeer.com/v3/publications").mock(
            return_value=httpx.Response(200, json=body)
        )
        pp = pubpeer_comments(["10.1/ABC", "10.1/other"])
    assert route.calls.last.request.content == b'{"dois":["10.1/abc","10.1/other"]}'
    assert pp["doi"].tolist() == ["10.1/ABC", "10.1/other"]
    assert pp["total_comments"].tolist() == [3, 0]
    assert pp["users"].tolist()[0] == "Ann, Bob"


def test_connection_failure_gives_none_after_three_tries() -> None:
    # metacheck 0.4.4.41: asked up to 3 times; no answer at all gives NULL, not an error
    with respx.mock() as router:
        route = router.post("https://pubpeer.com/v3/publications").mock(
            side_effect=httpx.ConnectError("down")
        )
        assert pubpeer_comments(["10.1/abc"]) is None
    assert route.call_count == 3


def test_a_busy_answer_is_asked_again() -> None:
    body = {"feedbacks": [{"id": "10.1/abc", "total_comments": 2, "url": "u", "users": "A"}]}
    with respx.mock() as router:
        route = router.post("https://pubpeer.com/v3/publications").mock(
            side_effect=[httpx.Response(503), httpx.Response(200, json=body)]
        )
        pp = pubpeer_comments(["10.1/abc"])
    assert route.call_count == 2
    assert pp["total_comments"].tolist() == [2]


def test_a_client_error_is_not_asked_again() -> None:
    with respx.mock() as router:
        route = router.post("https://pubpeer.com/v3/publications").mock(
            return_value=httpx.Response(404)
        )
        assert pubpeer_comments(["10.1/abc"]) is None
    assert route.call_count == 1
