"""Port of metacheck tests/testthat/test-doi.R."""

from __future__ import annotations

import math

import httpx
import pandas as pd
import pytest
import respx

from metacheck.db.doi import doi_clean, doi_lookup, doi_resolves, doi_valid_format

EXP = "10.1038/nphys1170"


# doi_lookup ------------------------------------------------------------------


def test_doi_lookup_empty() -> None:
    for doi in (None, []):
        info = doi_lookup(doi)
        assert list(info.columns) == ["doi"]
        assert len(info) == 0


def test_doi_lookup_one(apis) -> None:
    info = doi_lookup("10.7717/peerj.4375")
    assert len(info) == 1
    assert info["title"].iat[0] == (
        "The state of OA: a large-scale analysis of the prevalence and impact of Open Access articles"
    )


def test_doi_lookup_na(apis) -> None:
    info = doi_lookup([None])
    assert len(info) == 1
    assert pd.isna(info["title"].iat[0])


def test_doi_lookup_multiple(apis) -> None:
    info = doi_lookup(["10.1177/2515245920970949", "10.1037/0003-066x.54.6.408"])
    assert info["title"].tolist() == [
        "Improving Transparency, Falsifiability, and Rigor by Making Hypothesis Tests Machine-Readable",
        "The origins of sex differences in human behavior: Evolved dispositions versus social roles.",
    ]
    assert list(info.columns) == [
        "doi",
        "type",
        "title",
        "container",
        "year",
        "author",
        "volume",
        "issue",
        "first_page",
        "last_page",
        "editor",
        "publisher",
        "url",
    ]


def test_doi_lookup_http_error_gives_an_na_row(apis) -> None:
    # U12: metacheck's `return(NULL)` inside tryCatch() leaves doi_lookup() entirely
    info = doi_lookup(["10.7717/peerj.4375", "10.9999/not.recorded"])
    assert len(info) == 2
    assert info["doi"].iat[0] == "10.7717/peerj.4375"
    # a failed lookup keeps its DOI (metacheck 0.5.2: C-9)
    assert info["doi"].iat[1] == "10.9999/not.recorded"
    assert pd.isna(info["title"].iat[1])


def test_doi_lookup_non_json_drops_slot() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.raw_path.endswith(b"html"):
            return httpx.Response(200, html="<html></html>")
        return httpx.Response(
            200, json={"DOI": "10.1/json", "title": "T", "page": "5-9", "author": []}
        )

    with respx.mock() as router:
        router.route(host="doi.org").mock(side_effect=handler)
        info = doi_lookup(["10.1/html", "10.1/json", None])
    # U12: one row per DOI (R deletes the HTML slot and shifts the rows)
    assert len(info) == 3
    assert info["doi"].iat[0] == "10.1/html"
    assert info["doi"].iat[1] == "10.1/json"
    assert info["first_page"].iat[1] == "5" and info["last_page"].iat[1] == "9"
    assert info["author"].iat[1] == ""
    assert pd.isna(info["doi"].iat[2])


# doi_clean -------------------------------------------------------------------


@pytest.mark.parametrize(
    "doi",
    ["https://doi.org/10.1038/nphys1170", "doi:10.1038/nphys1170", "  DOI : 10.1038/nphys1170 "],
)
def test_doi_clean_prefixes(doi: str) -> None:
    assert doi_clean(doi) == EXP


def test_doi_clean_bad_unchanged() -> None:
    assert doi_clean("bad.doi") == "bad.doi"


def test_doi_clean_vector_and_list() -> None:
    doi = [
        "https://doi.org/10.1038/nphys1170",
        "doi:10.1038/nphys1170",
        "  DOI : 10.1038/nphys1170 ",
        "10.1038/nphys1170",
        "",
        None,
    ]
    exp = [EXP] * 4 + ["", None]
    assert doi_clean(doi) == exp
    assert doi_clean(tuple(doi)) == exp
    series = doi_clean(pd.Series(doi, index=list("abcdef")))
    assert series.tolist() == exp and list(series.index) == list("abcdef")


def test_doi_clean_special_cases() -> None:
    assert (
        doi_clean("http://journals.plos.org/plosone/article?id=10.1371/journal.pone.0004153")
        == "10.1371/journal.pone.0004153"
    )
    # the start matches at the first 10.###
    assert doi_clean("10.1234/more.10.2345") == "10.1234/more.10.2345"
    assert doi_clean("10.1234/mypaper#section") == "10.1234/mypaper"
    assert doi_clean("10.1234/mypaper/full") == "10.1234/mypaper"


# doi_valid_format ------------------------------------------------------------


def test_doi_valid_format() -> None:
    assert doi_valid_format("10.1038/nphys1170") is True
    assert doi_valid_format("no10.1038/nphys1170") is False
    assert doi_valid_format(None) is False
    assert doi_valid_format(["10.1038/nphys1170", "bad", None]) == [True, False, False]
    assert doi_valid_format("10.1002/(SICI)1099-1611(200001/02)9:1<11::AID-PON424>3.0.CO;2-Z")


# doi_resolves ----------------------------------------------------------------


def test_doi_resolves(apis) -> None:
    assert doi_resolves("10.1038/nphys1170") is True
    assert doi_resolves("10.1234/invalid.doi") is False
    assert doi_resolves(None) is None
    assert doi_resolves("") is None
    assert doi_resolves("bad.doi") is False
    doi = ["10.1038/nphys1170", "10.1234/invalid.doi", "bad.doi", None]
    assert doi_resolves(doi) == [True, False, False, None]


@pytest.mark.parametrize(
    "doi",
    ["https://doi.org/10.1038/nphys1170", "doi:10.1038/nphys1170", "  DOI : 10.1038/nphys1170 "],
)
def test_doi_resolves_cleans(apis, doi: str) -> None:
    assert doi_resolves(doi) is True


def test_doi_resolves_lists(apis) -> None:
    assert doi_resolves(["10.1038/nphys1170", "10.1234/invalid.doi", None]) == [True, False, None]
    nested = [["10.1038/nphys1170", "10.1234/invalid.doi"], ["10.1038/nphys1170", None]]
    assert doi_resolves(nested) == [True, False, True, None]


def test_doi_resolves_response_codes() -> None:
    codes = {"a": 1, "b": 100, "c": 2, "d": 200, "e": 3}

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.url.raw_path.split(b"%2F")[-1].split(b"?")[0].decode()
        if key == "server":
            return httpx.Response(404, json={"responseCode": 100})
        if key == "down":
            raise httpx.ConnectError("down")
        if key == "html":
            return httpx.Response(200, html="<p>")
        return httpx.Response(200, json={"responseCode": codes[key]})

    with respx.mock() as router:
        router.route(host="doi.org").mock(side_effect=handler)
        res = doi_resolves(
            [f"10.1000/{k}" for k in codes] + ["10.1000/server", "10.1000/down", "10.1000/html"]
        )
    assert res == [True, False, None, False, None, False, None, None]


def test_doi_lookup_year_and_authors() -> None:
    body = {
        "DOI": "10.1/x",
        "type": "journal-article",
        "title": "A title",
        "container-title": "J",
        "published": {"date-parts": [[2020, 1, 2]]},
        "author": [{"family": "Smith", "given": "A"}, {"name": "Org"}],
        "editor": [{"given": "E", "family": "F"}],
        "volume": "1",
    }
    with respx.mock() as router:
        router.get("https://doi.org/10.1%2Fx").mock(return_value=httpx.Response(200, json=body))
        info = doi_lookup("10.1/x")
    assert info["year"].iat[0] == 2020
    # U12: an organisation is named (R pastes "character(0)")
    assert info["author"].iat[0] == "Smith, A; Org"
    assert info["editor"].iat[0] == "E; F"
    assert not math.isnan(float(info["year"].iat[0]))


def test_doi_clean_percent_entities_and_sici() -> None:
    # Wiley percent-encoded Unicode hyphen and BioOne/ESA SICI square brackets
    assert (
        doi_clean("10.1111/j.1461%E2%80%900248.2007.01033.x") == "10.1111/j.1461-0248.2007.01033.x"
    )
    sici = "10.1890/0012-9658(2002)083%5B2352:CARTAP%5D2.0.CO;2"
    assert doi_clean(sici) == "10.1890/0012-9658(2002)083[2352:CARTAP]2.0.CO;2"
    assert doi_valid_format(doi_clean(sici)) is True

    # HTML entities inside DOIs and dual-issue "&" DOIs
    assert (
        doi_clean(
            "10.1002/1097-4679%28197901%2935%3A1%26lt%3B60%3A%3Aaid-jclp2270350106%26gt%3B3.0.co%3B2-r"
        )
        == "10.1002/1097-4679(197901)35:1<60::aid-jclp2270350106>3.0.co;2-r"
    )
    assert doi_clean("10.1128/JVI.75.19.9129&ndash;9141.2001") == "10.1128/JVI.75.19.9129-9141.2001"
    assert doi_clean("10.1207/s15327051hci1901%26amp%3B2%5F7") == "10.1207/s15327051hci1901&2_7"
    assert doi_valid_format("10.1207/s15327752jpa5503&4_10") is True
    assert doi_clean("10.1101/109876&x00A0;") == "10.1101/109876"
    # numeric entity &#160; decoded before "#" fragment stripping
    assert doi_clean("10.1101/109876&#160;end") == "10.1101/109876end"

    # encoded %23, %20, %252F and balanced %5B/%5D preserved safely and idempotently
    assert doi_clean("10.1234/abc%23def#frag") == "10.1234/abc%23def"
    assert doi_clean(doi_clean("10.1234/abc%23def#frag")) == "10.1234/abc%23def"
    assert doi_clean("10.1000/a%252Fb") == "10.1000/a%252Fb"
    assert doi_clean(doi_clean("10.1000/a%252Fb")) == "10.1000/a%252Fb"
    assert doi_clean("10.1000/a%20b") == "10.1000/a%20b"
    assert doi_clean("10.1000/a%5B1%5D") == "10.1000/a[1]"
    assert doi_clean(doi_clean("10.1000/foo%5D")) == doi_clean("10.1000/foo%5D")

    # SICI check character ";2-#" is preserved
    sici_hash = "10.1002/(SICI)1097-0193(1998)6:3<160::AID-HBM5>3.0.CO;2-#"
    assert doi_clean(sici_hash) == sici_hash
    assert doi_valid_format(sici_hash) is True

    # stray %, NUL, newline, invalid UTF-8 do not error
    assert doi_clean("10.1000/50%off%2Fx") == "10.1000/50%off/x"
    assert doi_clean("10.1/a%zz") == "10.1/a%zz"
    assert doi_clean("10.1/a%00b") == "10.1/a%00b"
    assert doi_clean("10.1/a%0Ab") == "10.1/a%0Ab"
    assert doi_clean("10.1/a%E9b") == "10.1/a%E9b"
    assert doi_valid_format("10.1016/j,jneumeth.2006.11.017") is False


def test_doi_lookup_scalar_json_and_null_date_parts(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_batch(urls, **kwargs):
        return [
            httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b'"scalar-string"',
            ),
            httpx.Response(
                200,
                headers={"content-type": "application/json"},
                content=b'{"DOI":"10.1/x","title":"T","published":{"date-parts":[[null]]}}',
            ),
        ]

    monkeypatch.setattr("metacheck.http.batch_query", fake_batch)
    res = doi_lookup(["10.1/scalar", "10.1/x"])
    assert len(res) == 2
    assert pd.isna(res["title"].iloc[0])
    assert res["title"].iloc[1] == "T"
    assert pd.isna(res["year"].iloc[1])


def test_doi_resolves_429_5xx_na_and_forwards_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    seen_timeout: list[float | None] = []

    def fake_batch(urls, timeout_s=None, **kwargs):
        seen_timeout.append(timeout_s)
        return [httpx.Response(429), httpx.Response(503), httpx.Response(404)]

    monkeypatch.setattr("metacheck.http.batch_query", fake_batch)
    res = doi_resolves(["10.1038/a", "10.1038/b", "10.1038/c"], timeout=7)
    assert seen_timeout == [7]
    assert res == [None, None, False]
