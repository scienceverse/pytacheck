"""Tests for metacheck.db.semanticscholar (port of test-db-semanticscholar.R)."""

from __future__ import annotations

import json

import httpx
import pandas as pd
import pytest

from metacheck.db import semanticscholar as s2_db


def test_semanticscholar_query_preprint_only_from_arxiv(monkeypatch: pytest.MonkeyPatch) -> None:
    records = [
        {
            "title": "A",
            "year": 2020,
            "venue": "",
            "externalIds": {"ArXiv": "2001.1"},
            "authors": [{"name": "Ann van Dijk"}],
        },
        {
            "title": "B",
            "year": 2020,
            "venue": "Journal of Examples",
            "externalIds": {"ArXiv": "2001.2", "DOI": "10.1/b"},
            "authors": [],
        },
        {
            "title": "C",
            "year": 2020,
            "venue": "International Conference on Machine Learning",
            "externalIds": {"ArXiv": "2001.3"},
            "publicationTypes": ["Conference"],
            "authors": [],
        },
    ]
    monkeypatch.setattr(s2_db._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "metacheck.http.batch_query",
        lambda urls, **_k: [
            httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=json.dumps({"data": [records[j]]}).encode(),
            )
            for j in range(len(urls))
        ],
    )
    out = s2_db.semanticscholar_query(["A", "B", "C"])
    assert [None if pd.isna(v) else v for v in out["type"].tolist()] == [
        "Preprint",
        None,
        "Conference",
    ]
    assert out["authors"].iloc[0] == "van Dijk, Ann"


def test_semanticscholar_query_empty_data_vs_invalid_envelope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(s2_db._utils, "online", lambda *_a, **_k: True)
    monkeypatch.setattr(
        "metacheck.http.batch_query",
        lambda urls, **_k: [
            httpx.Response(
                200, headers={"content-type": "application/json"}, content=b'{"data":[]}'
            ),
            httpx.Response(
                200, headers={"content-type": "application/json"}, content=b'{"unexpected":1}'
            ),
        ],
    )
    out = s2_db.semanticscholar_query(["No match title", "Broken response title"])
    assert out["query"].tolist() == [2]
    assert out["error"].tolist() == [True]
