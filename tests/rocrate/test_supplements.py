"""Port of tests/testthat/test-publisher-supplements.R."""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pytest

from metacheck.archives import supplements as S

FORMATS = Path(__file__).resolve().parents[2] / "upstream/metacheck/tests/testthat/fixtures/formats"


def _read(*names: str):
    import metacheck as mc

    paths = [str(FORMATS / n) for n in names]
    return mc.read(paths[0] if len(paths) == 1 else paths)


def test_supplements_without_the_web() -> None:
    import metacheck as mc

    g = mc.read(mc.demofile("xml"))
    assert len(S.supplement_links(g)) == 0
    assert len(S.supplement_files(g, lookup=False)) == 0

    p = _read("jats_cases.xml")
    links = S.supplement_links(p)
    assert links["href"].tolist() == ["https://doi.org/10.1234/jtc.2026.001"]
    s = S.supplement_files(p, lookup=False)
    assert s["file_name"].tolist() == ["s1_data.csv"]
    assert s["file_url"].tolist() == ["https://doi.org/10.1234/jtc.2026.001.s001"]
    assert s["source"].tolist() == ["address in the XML"]
    assert s["repo_url"].tolist() == links["href"].tolist()

    w = S.supplement_files(_read("wiley_cases.xml"), lookup=False)
    assert w["file_name"].tolist() == ["tst10101-sup-0001-Appendix.pdf"]
    assert pd.isna(w["file_url"].iloc[0])
    assert w["source"].tolist() == ["no address for automatic download"]
    assert w["page_url"].tolist() == [
        "https://onlinelibrary.wiley.com/action/downloadSupplement?doi=10.1111%2Ftst.10101"
        "&file=tst10101-sup-0001-Appendix.pdf"
    ]

    both = _read("jats_cases.xml", "wiley_cases.xml")
    assert len(S.supplement_links(both)) == 2
    assert sorted(S.supplement_files(both, lookup=False)["paper_id"].tolist()) == [
        "jats_cases",
        "wiley_cases",
    ]


def test_supplement_page() -> None:
    assert S._supplement_page("10.1177/0956797620000000", "sj-pdf-1.pdf") == [
        "https://journals.sagepub.com/doi/suppl/10.1177/0956797620000000/suppl_file/sj-pdf-1.pdf"
    ]
    assert (
        S._supplement_page("10.1371/journal.pone.0000001", ["a.csv", "b.csv"])
        == ["https://doi.org/10.1371/journal.pone.0000001"] * 2
    )


def test_supplement_copies() -> None:
    zip_ = "PMC1_supplementary_files.zip"
    supp = pd.DataFrame(
        {
            "paper_id": ["a"] * 3,
            "repo_url": ["https://doi.org/10.1/x"] * 3,
            "file_name": ["Data.csv", "appendix.docx", zip_],
            "file_size": [100, None, None],
        }
    )
    repo = pd.DataFrame(
        {
            "paper_id": ["a", "a", "a", "b"],
            "repo_url": ["https://osf.io/abcde"] * 4,
            "file_name": ["data.csv", "script.R", "s1.csv", "appendix.docx"],
            "file_size": [100, 5, 7, 9],
        }
    )
    listed = pd.DataFrame({"paper_id": ["a"], "file_name": [zip_], "holds": ["S1.csv; script.R"]})
    got = S._supplement_copies(supp, repo, listed)["copy_of"].tolist()
    assert got[0] == "https://osf.io/abcde" and pd.isna(got[1]) and got[2] == "https://osf.io/abcde"
    repo.loc[0, "file_size"] = 99
    assert pd.isna(S._supplement_copies(supp, repo, listed)["copy_of"].iloc[0])
    listed["holds"] = ["S1.csv; other.csv"]
    assert pd.isna(S._supplement_copies(supp, repo, listed)["copy_of"].iloc[2])
    assert S._supplement_copies(supp, repo.iloc[0:0])["copy_of"].isna().all()


def test_supplement_report() -> None:
    assert S._supplement_report(None)["summary"] is None
    supp = pd.DataFrame(
        {
            "file_path": ["data.csv", "appendix.docx", "code.R"],
            "file_type": ["data", "text", "code"],
            "file_url": ["https://x.org/data.csv", None, "https://x.org/code.R"],
            "page_url": ["https://doi.org/10.1/x"] * 3,
            "copy_of": [None, None, "https://osf.io/abcde"],
        }
    )
    r = S._supplement_report(supp)
    assert "hosts 3 supplementary files" in r["summary"]
    assert "1 of them is also in a repository" in r["summary"]
    assert "1 could not be downloaded automatically" in r["summary"]
    assert r["report"][0] == "#### Supplementary files hosted by the publisher"


def test_figure_files_asks_europe_pmc_once_per_paper(monkeypatch: pytest.MonkeyPatch) -> None:
    from metacheck.papers.io import test_paper

    p = test_paper(["x"])
    p.info["doi"] = pd.Series(["10.1371/journal.pone.0000001"], dtype="string")
    p.figure = pd.DataFrame(
        {
            "figure_id": pd.Series(range(1, 6), dtype="Int64"),
            "image_file": [f"fig{i}.png" for i in range(1, 6)],
            "label": [f"Fig {i}" for i in range(1, 6)],
            "caption": ["c"] * 5,
        }
    )
    asked = []
    answer: list[str | None] = [None]

    def fake(doi: str, cache: bool = False) -> str | None:
        asked.append(doi)
        return answer[0]

    monkeypatch.setattr(S, "_europepmc_supplements", fake)
    out = S.figure_files(p)
    assert len(asked) == 1
    assert len(out) == 5
    assert set(out["source"]) == {"no address for automatic download"}
    asked.clear()
    answer[0] = "PMC123"
    out = S.figure_files(p)
    assert len(asked) == 1
    assert set(out["source"]) == {"Europe PMC"}
    assert out["file_url"].str.contains("PMC123").all()


def test_lookup_against_recorded_answers() -> None:
    """lookup=TRUE with the answers of tests/rocrate/mocks_supp (see make_supp_mocks.py): Europe
    PMC's zip for a file without an address, a file DOI's name and size from a HEAD request,
    and one Europe PMC question per paper for its figures."""
    from tests.httpmock import replay

    mocks = Path(__file__).resolve().parent / "mocks_supp"
    with replay(mocks) as router:
        s = S.supplement_files(_read("jats_cases.xml", "wiley_cases.xml", "apa.xml"))
        f = S.figure_files(_read("apa.xml", "jats_cases.xml", "wiley_cases.xml"))
        hosts = [c.request.url.host for c in router.calls]
    assert s["file_name"].tolist() == [
        "s1_data.csv",
        "PMC9000001_supplementary_files.zip",
        "emo0001047 supp.docx",
    ]
    assert s["source"].tolist() == ["address in the XML", "Europe PMC", "address in the XML"]
    assert s["holds"].iloc[1] == "tst10101-sup-0001-Appendix.pdf"
    assert s["file_size"].iloc[2] == 48213
    assert (f["source"] == "Europe PMC").tolist() == [False] * 8 + [True]
    assert f["file_url"].iloc[8].endswith("/PMC9000002/supplementaryFiles?includeInlineImage=true")
    # supplements: wiley's Europe PMC question and apa's HEAD; figures: apa and jats_cases once each
    assert hosts.count("www.ebi.ac.uk") == 3
    assert hosts.count("doi.org") == 1


def test_supplement_files_blocks_ssrf_urls_and_redirects(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    import respx

    from metacheck.papers.io import test_paper

    paper = test_paper(["See supplementary files."])
    paper.info["doi"] = pd.Series(["10.1234/ssrf.2026.001"], dtype="string")
    paper.supplement = pd.DataFrame(
        {
            "paper_id": [paper.paper_id] * 3,
            "file_name": ["loopback.csv", "meta", "redir_item"],
            "url": [
                "http://127.0.0.1/secret.csv",
                "http://169.254.169.254/latest/meta-data/",
                "https://public.example/redir",
            ],
            "doi": [None, None, None],
            "label": ["S1", "S2", "S3"],
            "caption": ["loopback", "metadata", "redirect"],
        }
    )
    monkeypatch.setattr(S, "_europepmc_supplements", lambda *_a, **_k: None)

    with respx.mock(assert_all_called=False) as router:
        loop_csv = router.head("http://127.0.0.1/secret.csv").mock(return_value=httpx.Response(200))
        loop_root = router.head("http://127.0.0.1/").mock(return_value=httpx.Response(200))
        meta_route = router.head("http://169.254.169.254/latest/meta-data/").mock(
            return_value=httpx.Response(200)
        )
        redir_route = router.head("https://public.example/redir").mock(
            return_value=httpx.Response(302, headers={"Location": "http://127.0.0.1/"})
        )
        out = S.supplement_files(paper, lookup=True)

    assert loop_csv.call_count == 0
    assert loop_root.call_count == 0
    assert meta_route.call_count == 0
    assert redir_route.call_count == 1
    assert out["file_url"].isna().all()
    assert set(out["source"]) == {"no address for automatic download"}


def test_an_error_of_europe_pmc_is_not_kept_as_no_files(monkeypatch: pytest.MonkeyPatch) -> None:
    """An error status with a JSON body is no answer, so the next run asks again."""
    import httpx

    from metacheck import http
    from metacheck.archives import info_cache

    kept: list[object] = []
    monkeypatch.setattr(info_cache, "_repo_info_cache_get", lambda *_a: None)
    monkeypatch.setattr(info_cache, "_repo_info_cache_put", lambda *a: kept.append(a))
    hit = {"doi": "10.1/a", "pmcid": "PMC1", "hasSuppl": "Y"}
    answers = iter(
        [
            httpx.Response(503, json={"resultList": {"result": []}}),
            httpx.Response(200, json={"resultList": {"result": [hit]}}),
        ]
    )
    monkeypatch.setattr(http, "request", lambda *_a, **_k: next(answers))
    assert S._europepmc_supplements("10.1/a", cache=True) is None
    assert kept == []
    assert S._europepmc_supplements("10.1/a", cache=True) == "PMC1"
    assert len(kept) == 1
