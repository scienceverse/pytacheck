"""Tests for metacheck.db.scienceverse (port of test-db-scienceverse.R)."""

from __future__ import annotations

import httpx
import pandas as pd
import pytest
import respx

from metacheck.db import scienceverse as sv


def test_arguments_checked_before_request(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_a, **_k):
        raise AssertionError("no request expected")

    monkeypatch.setattr("metacheck.http.request", boom)
    with pytest.raises(ValueError, match="one character string"):
        sv.scienceverse_search(["a", "b"])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="one character string"):
        sv.scienceverse_search(None)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="should be one of"):
        sv.scienceverse_search("a", "nonsense")
    with pytest.raises(ValueError, match="name of one table"):
        sv.scienceverse_table("variables; drop")
    with pytest.raises(ValueError, match="one character string"):
        sv.scienceverse_sql(1)  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="named"):
        sv.scienceverse_sql("select :a", [1])  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="named"):
        sv.scienceverse_sql("select :a", "x")  # type: ignore[arg-type]


def test_scienceverse_search_url_and_dataframe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SCIENCEVERSE_API_URL", "https://example.org/sv-api/")
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(
            200,
            json={
                "ok": True,
                "rows": [
                    {"scale_id": 1, "name": "Self-Esteem", "alpha": 0.8},
                    {"scale_id": 2, "name": None, "alpha": 0.75},
                ],
                "columns": ["scale_id", "name", "alpha"],
                "truncated": False,
            },
        )

    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        res = sv.scienceverse_search("rosenberg self-esteem", "scales")

    assert sent[0].startswith("https://example.org/sv-api/scienceverse/search_scales.json?")
    assert "q=rosenberg%20self-esteem" in sent[0] or "q=rosenberg+self-esteem" in sent[0]
    assert "_shape=objects" in sent[0]
    assert "_extra=columns" in sent[0]
    assert isinstance(res, pd.DataFrame)
    assert list(res.columns) == ["scale_id", "name", "alpha"]
    assert res["scale_id"].tolist() == [1, 2]
    assert res["name"].iloc[0] == "Self-Esteem"
    assert pd.isna(res["name"].iloc[1])
    assert res["alpha"].tolist() == [0.8, 0.75]


def test_scienceverse_search_empty_truncated_and_html_error() -> None:
    payload: dict = {"ok": True, "rows": [], "columns": ["a", "b"], "truncated": False}
    status = 200

    with respx.mock() as router:
        router.route().mock(side_effect=lambda _req: httpx.Response(status, json=payload))

        res = sv.scienceverse_search("zzz")
        assert len(res) == 0
        assert list(res.columns) == ["a", "b"]

        payload = {
            "ok": True,
            "rows": [{"a": 1, "b": "x"}],
            "columns": ["a", "b"],
            "truncated": True,
        }
        with pytest.warns(UserWarning, match="only the best 1"):
            res = sv.scienceverse_search("age")
        assert len(res) == 1

        status = 400
        payload = {
            "ok": False,
            "error": "<p>SQL query took too long.</p>",
            "rows": [],
            "columns": [],
        }
        with pytest.raises(
            RuntimeError, match=r"The Scienceverse Database search API: SQL query took too long\."
        ):
            sv.scienceverse_sql("select 1")


def test_scienceverse_table_filters_pages_and_max_rows() -> None:
    sent: list[str] = []

    def page(ids: list[int], nxt: str | None) -> dict:
        return {
            "rows": [{"variable_id": i, "name": 5 if i == 3 else "v"} for i in ids],
            "columns": ["variable_id", "name", "study_id", "n"],
            "truncated": False,
            "next": nxt,
        }

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        sent.append(url)
        body = page([1, 2], "2") if "_next=" not in url else page([3], None)
        return httpx.Response(200, json=body)

    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        res = sv.scienceverse_table("variables", study_id="rb-1", n__gt=10, search="age")

    assert len(sent) == 2
    assert "/scienceverse/variables.json?" in sent[0]
    assert "study_id=rb-1" in sent[0]
    assert "n__gt=10" in sent[0]
    assert "_search=age" in sent[0]
    assert "_size=1000" in sent[0]
    assert "_next=2" in sent[1]
    assert res["variable_id"].tolist() == [1, 2, 3]
    assert res["name"].tolist() == ["v", "v", "5"]

    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        with pytest.raises(ValueError, match="The table variables has no column max"):
            sv.scienceverse_table("variables", max=3, name__startswith="a")

    sent.clear()
    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        with pytest.warns(UserWarning, match="More than 2 rows"):
            res = sv.scienceverse_table("variables", max_rows=2)
    assert len(sent) == 1
    assert "_size=2" in sent[0]
    assert len(res) == 2


def test_scienceverse_sql_params_and_truncated() -> None:
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(str(request.url))
        return httpx.Response(
            200,
            json={"ok": True, "rows": [{"n": 3}], "columns": ["n"], "truncated": True},
        )

    with respx.mock() as router:
        router.route().mock(side_effect=handler)
        with pytest.warns(UserWarning, match="limit and offset"):
            res = sv.scienceverse_sql(
                "select count(*) as n from scales where study_id = :s",
                params={"s": "rb-1"},
            )
    assert "/scienceverse/-/query.json?" in sent[0]
    assert "s=rb-1" in sent[0]
    assert res["n"].tolist() == [3]
