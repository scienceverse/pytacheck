"""metacheck 0.4.4.40 to 0.5.2.26 changes to ckan_info(), cran_info() and icpsr_info().

Port of the tests added to test-archive-ckan.R (A1-19c) and test-archive-icpsr.R.
"""

from __future__ import annotations

from typing import Any

import httpx
import pandas as pd
import pytest

from metacheck import http
from metacheck.archives import seq
from metacheck.archives.ckan import ckan_info
from metacheck.archives.cran import cran_info
from metacheck.archives.icpsr import _icpsr_doi_of, icpsr_info


def _json_answers(urls: list[str], *a: Any, **k: Any) -> list[httpx.Response]:
    out = []
    for u in urls:
        if "package_show" in u:
            body = {"result": {"title": "A CKAN dataset"}}
        else:
            body = {"data": {"attributes": {"titles": [{"title": "An ICPSR deposit"}]}}}
        out.append(
            httpx.Response(
                200,
                json=body,
                request=httpx.Request("GET", u),
            )
        )
    return out


CASES = {
    "ckan": (
        ckan_info,
        "https://data.cnra.ca.gov/dataset/statewide-crop-mapping",
        "A CKAN dataset",
        ".ckan",
    ),
    "cran": (cran_info, "https://CRAN.R-project.org/package=Reol", "A CRAN package", ".cran"),
    "icpsr": (icpsr_info, "https://doi.org/10.3886/E195681V1", "An ICPSR deposit", ".icpsr"),
}


@pytest.mark.parametrize("host", list(CASES))
def test_info_returns_a_table_of_links_with_the_records_joined(
    host: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # they returned one row per distinct link, without the table's other columns; the other
    # *_info() functions return the table they were given
    monkeypatch.setattr(http, "batch_query", _json_answers)
    cran_json = '{"Package":"Reol","Title":"A CRAN package"}'
    monkeypatch.setattr(seq, "_seq_fetch", lambda url: {"text": cran_json, "unreachable": False})
    f, u, title, suffix = CASES[host]
    tb = pd.DataFrame({"text_id": [1, 2, 3, 4], "link": [u, None, u, ""], "note": list("abcd")})
    info = f(tb, id_col="link")
    # one row per row of the table, its columns kept and first
    assert len(info) == 4
    assert list(info.columns[:3]) == list(tb.columns)
    assert info["note"].tolist() == tb["note"].tolist()
    assert [None if pd.isna(v) else v for v in info["title"]] == [title, None, title, None]
    assert info["error"].isna().all()
    # by number, and a column the table already has gets the suffix
    tb2 = pd.DataFrame({"link": [u], "title": ["the paper's own"]})
    info = f(tb2, id_col=1)
    assert info["title"].tolist() == ["the paper's own"]
    assert info[f"title{suffix}"].tolist() == [title]
    # a table without a link to look up keeps its rows, with empty records
    info = f(pd.DataFrame({"link": [None, ""], "n": [1, 2]}))
    assert len(info) == 2
    assert {"title", "error"} <= set(info.columns)
    assert info["title"].isna().all()
    # a vector gives one row per distinct link, as before
    info = f([u, None, u, ""])
    assert len(info) == 1
    assert info.iloc[0, 0] == u
    assert len(f([])) == 0


def test_icpsr_doi_of_gives_each_link_its_own_doi() -> None:
    # a link with "10.3886/" that is not a study's DOI moved the DOIs of the other links one
    # place in metacheck, and alone it stopped with "replacement has length zero"
    links = [
        "https://doi.org/10.3886/W4",
        "https://doi.org/10.3886/E195681V1",
        "https://doi.org/10.3886/ICPSR36138.v1",
        None,
    ]
    assert _icpsr_doi_of(links) == [None, "10.3886/E195681V1", "10.3886/ICPSR36138.v1", None]
    assert _icpsr_doi_of(links[0]) is None
    assert _icpsr_doi_of([]) == []


def test_sequence_archive_records_second_title_one_word_names_no_samples_empty_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # (A2-5) (a) an ArrayExpress title given only among the study's own attributes
    import json

    j = {
        "attributes": [
            {"name": "Title", "value": "Top level title"},
            {"name": "ReleaseDate", "value": "2020-01-02"},
        ],
        "section": {"attributes": [], "subsections": []},
    }
    monkeypatch.setattr(
        seq, "_seq_fetch", lambda url: {"text": json.dumps(j), "unreachable": False}
    )
    x = seq._seq_arrayexpress_info(
        "https://www.ebi.ac.uk/biostudies/arrayexpress/studies/E-MTAB-6487"
    )
    assert x["title"].tolist() == ["Top level title"]
    assert x["publication_date"].tolist() == ["2020-01-02"]

    # (b) a contributor of one word is written once; (d) no institute and no summary give NA,
    # as the other archives do; (c) no sample is 0 samples
    txt = (
        "^SERIES = GSE149523\n!Series_title = A title\n"
        "!Series_contributor = Manish,V,Bais\n!Series_contributor = Consortium\n"
    )
    monkeypatch.setattr(seq, "_seq_fetch", lambda url: {"text": txt, "unreachable": False})
    monkeypatch.setattr(seq, "_seq_get", lambda url: None if "ftp" in url else txt)
    monkeypatch.setattr(seq, "_seq_geo_suppl_bytes", lambda acc: float("nan"))
    x = seq._seq_geo_info("https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE149523")
    assert x["creators"].tolist() == ["Manish Bais; Consortium"]
    assert pd.isna(x["organisation"].iloc[0])
    assert pd.isna(x["description"].iloc[0])
    assert seq.seq_archive_size(x)["units"].tolist() == [0]


def test_seq_archive_size_keeps_the_other_sizes_when_one_ena_answer_cannot_be_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # (E-10)
    info = pd.DataFrame(
        {
            "seq_url": [
                "https://www.ebi.ac.uk/ena/browser/view/PRJNA000001",
                "https://www.ebi.ac.uk/ena/browser/view/PRJNA000002",
                "https://www.ebi.ac.uk/ena/browser/view/PRJNA000003",
                "https://www.ebi.ac.uk/ena/browser/view/PRJNA770129",
                "https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE149523",
            ],
            "accession": ["PRJNA000001", "PRJNA000002", "PRJNA000003", "PRJNA770129", "GSE149523"],
            "repo_type": ["ena", "ena", "ena", "ena", "geo"],
            "study": [None, None, None, "PRJNA770129", None],
        }
    )
    header = "run_accession\tfastq_bytes\tsubmitted_bytes\n"

    def request(method: str, url: str, *a: Any, **k: Any) -> httpx.Response:
        def answer(body: str) -> httpx.Response:
            return httpx.Response(200, content=body.encode(), request=httpx.Request(method, url))

        # an empty answer, a file report without runs, a message instead of a report
        if "PRJNA000001" in url:
            return answer("")
        if "PRJNA000002" in url:
            return answer(header)
        if "PRJNA000003" in url:
            return answer('[{"message":"No results."}]')
        if "PRJNA770129" in url:
            return answer(header + "SRR1\t100;200\t\nSRR2\t\t300\n")
        if "ftp.ncbi" in url:
            return answer("<a>x</a> 2020-01-01 10:00  550K\n")
        if "GSE149523" in url:
            return answer(
                "^SERIES = GSE149523\n!Series_sample_id = GSM1\n!Series_sample_id = GSM2\n"
            )
        return httpx.Response(404, request=httpx.Request(method, url))

    monkeypatch.setattr(http, "request", request)
    assert (
        seq._seq_fetch("https://www.ebi.ac.uk/ena/portal/api/filereport?accession=PRJNA000001")[
            "text"
        ]
        is None
    )
    s = seq.seq_archive_size(info)
    assert s["seq_url"].tolist() == info["seq_url"].tolist()
    assert [None if pd.isna(v) else v for v in s["units"]] == [None, 0, None, 2, 2]
    assert [None if pd.isna(v) else v for v in s["unit"]] == [None, "runs", None, "runs", "samples"]
    assert [None if pd.isna(v) else v for v in s["bytes"]] == [None, 0, None, 600, 550000]

    # any other error in one record: NA for that record alone
    def boom(acc: str) -> float:
        raise RuntimeError("an unreadable listing")

    monkeypatch.setattr(seq, "_seq_geo_suppl_bytes", boom)
    s = seq.seq_archive_size(info)
    assert [None if pd.isna(v) else v for v in s["units"]] == [None, 0, None, 2, None]
    assert [None if pd.isna(v) else v for v in s["bytes"]] == [None, 0, None, 600, None]
