"""Port of upstream 0.5.2.39 -> 0.6.1.2 IO tests (docx, grobid, read, bibr_convert, corpus)."""

from __future__ import annotations

import re
from pathlib import Path

import httpx
import pandas as pd
import pytest

import metacheck as pc
from metacheck import http
from metacheck.io import bibr_convert
from metacheck.io.bibr_corpus import list_bibr_corpus, read_bibr_corpus, write_bibr_jsonl
from metacheck.io.docx import _fallback_parse_one_reference
from metacheck.io.grobid import _grobid_to_bibr, _xml2bib
from metacheck.io.read import _paper_repair_text, _repair_links
from tests.io.conftest import api

# -- DOCX #858: ? / ! title-journal split ----------------------------------------------------


def test_fallback_reference_parser_question_and_exclamation_title_journal_split() -> None:
    r = _fallback_parse_one_reference(
        "Job, V., Dweck, C. S., & Walton, G. M. (2010). Ego depletion: Is it all in your head? "
        "Psychological Science, 21(11), 1686-1693. https://doi.org/10.1177/0956797610384745"
    )
    assert r["title"] == "Ego depletion: Is it all in your head?"
    assert r["source"] == "Psychological Science"
    assert [r["volume"], r["issue"], r["fpage"], r["lpage"]] == ["21", "11", "1686", "1693"]

    r = _fallback_parse_one_reference("Roe, R. (2015). Is it real? Yes! Journal of Tests, 3, 1-9.")
    assert r["title"] == "Is it real? Yes!"
    assert r["source"] == "Journal of Tests"

    # A question mark inside a title ended by a full stop stays part of the title
    r = _fallback_parse_one_reference(
        "Roe, R. (2015). Is it real? A test of things. Journal of Tests, 3, 1-9."
    )
    assert r["title"] == "Is it real? A test of things"
    assert r["source"] == "Journal of Tests"

    # Without volume/pages (not an article), the title is left whole
    r = _fallback_parse_one_reference("Roe, R. (2015). What now? A guide to things.")
    assert r["title"] == "What now? A guide to things"


# -- GROBID: strip DOIs before year + exclude raw_reference notes ----------------------------


def test_grobid_strips_doi_digits_before_year_and_skips_raw_reference_notes(tmp_path: Path) -> None:
    xml_text = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<TEI xml:space="preserve" xmlns="http://www.tei-c.org/ns/1.0">'
        "<teiHeader><fileDesc><titleStmt><title>T</title></titleStmt></fileDesc></teiHeader>"
        "<text><body><div><head>Intro</head><p>Body text.</p></div></body>"
        '<back><div type="references"><listBibl>'
        '<biblStruct xml:id="b0">'
        '<analytic><title level="a">No Year Paper</title>'
        "<author><persName><surname>Doe</surname><forename>J</forename></persName></author>"
        '<idno type="DOI">10.1234/1999.01</idno></analytic>'
        '<monogr><title level="j">Journal</title></monogr>'
        '<note type="raw_reference">Doe, J. No Year Paper. https://doi.org/10.1234/1999.01</note>'
        "</biblStruct>"
        "</listBibl></div></back></text></TEI>"
    )
    tei_path = tmp_path / "doi_year.tei.xml"
    tei_path.write_text(xml_text, encoding="utf-8")

    # _xml2bib ignores note[@type='raw_reference'] and uses "no year" fallback
    from metacheck.io.xml import _xml_read_grobid, xml_find_first

    doc = _xml_read_grobid(tei_path)
    bib_node = xml_find_first(doc, ".//biblStruct")
    entry = _xml2bib(bib_node)
    assert entry["year"] == "no year"
    assert "10.1234/1999.01" not in str(entry.get("note", ""))

    # _grobid_to_bibr does not pull 1999 out of the DOI in the raw_reference note
    paper = _grobid_to_bibr(tei_path, schema_version="12.0")
    assert pd.isna(paper.bib["year"].iloc[0])


# -- read.py: wrapped 4TU.ResearchData UUID DOI & URL repair ---------------------------------


def test_repair_links_repairs_wrapped_4tu_uuid_dois_and_urls() -> None:
    xs = [
        "4TU.ResearchData dataset. https://doi.org/10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199.",
        "Multi-wrap: https://doi. org/ 10.4121/ 6ec9e536- afd3- 468a-\n9ca3- 8a5b5ad3c199.v1 (see note).",
        "Legacy label: 10.4121/UUID: 04b25e70-1234- 5678-9abc- DEF012345678, archived.",
        "Dataset page: https://data.4tu.nl/datasets/ decee3aa-f7e7- 4cbe-b320-15c0d3fc8504/1.",
    ]
    assert _repair_links(xs) == [
        "4TU.ResearchData dataset. https://doi.org/10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199.",
        "Multi-wrap: https://doi.org/10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199.v1 (see note).",
        "Legacy label: 10.4121/UUID:04b25e70-1234-5678-9abc-DEF012345678, archived.",
        "Dataset page: https://data.4tu.nl/datasets/decee3aa-f7e7-4cbe-b320-15c0d3fc8504/1.",
    ]


def test_repair_links_leaves_discretionary_hyphens_and_non_4tu_untouched() -> None:
    xs = [
        "See 10.1371/jour- nal.pone.0176706 for the original study.",
        "Archived at 10.5281/ze- nodo.10207005 and 10.5061/dry- ad.0cfxp.",
        "Also 10.1016/j.bio- psych.2007.05.018.",
        "Truncated UUID: 10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c19.",
        "Overlong trailing hex: 10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199a.",
        "Non-4TU host: https://evil.data.4tu.nl/datasets/decee3aa-f7e7- 4cbe-b320-15c0d3fc8504.",
        "Embedded path lookalike: https://example.org/data.4tu.nl/datasets/decee3aa-f7e7- 4cbe-b320-15c0d3fc8504.",
        "Extended hyphen suffix: 10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199-supplement.",
        "Extended underscore suffix: 10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199_raw.",
        "Sentence break before version-like word: 10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199. v1 was used.",
    ]
    assert _repair_links(xs) == xs
    # A wrapped UUID before ". v1 was used." repairs the UUID but keeps ". v1" separate
    assert (
        _repair_links("Sentence break: 10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199. v1 was used.")
        == "Sentence break: 10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199. v1 was used."
    )


def test_paper_repair_text_shifts_offsets_after_4tu_uuid_repair() -> None:
    s = "Data: https://doi.org/10.4121/6ec9e536-afd3- 468a-9ca3-8a5b5ad3c199 (van Vliet, 2025)."
    p = pc.Paper("t")
    p["text"] = pd.DataFrame({"text": [s], "text_id": [1]})
    p["url"] = pd.DataFrame(
        {
            "url_id": [1],
            "text_id": [1],
            "start": [s.index("https://doi")],
            "end": [s.index("8a5b5ad3c199") + 12],
        }
    )
    p["xref"] = pd.DataFrame(
        {
            "xref_id": [1],
            "text_id": [1],
            "start": [s.index("van Vliet")],
            "end": [s.index("2025") + 4],
        }
    )
    q = _paper_repair_text(p)
    repaired = q["text"]["text"].iloc[0]
    assert repaired == (
        "Data: https://doi.org/10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199 (van Vliet, 2025)."
    )
    assert repaired[q["url"]["start"].iloc[0] : q["url"]["end"].iloc[0]] == (
        "https://doi.org/10.4121/6ec9e536-afd3-468a-9ca3-8a5b5ad3c199"
    )
    assert repaired[q["xref"]["start"].iloc[0] : q["xref"]["end"].iloc[0]] == "van Vliet, 2025"


# -- bibr_convert: enrich_references, ocr_mode, expanded directory glob, timeout cancel ------


def test_convert_bibr_serve_opts_and_directory_glob(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_dir = tmp_path / "inputs"
    src_dir.mkdir()
    for name in ("a.html", "b.XHTML", "c.epub", "d.nxml", "skip.txt"):
        (src_dir / name).write_bytes(b"content")

    seen_posts: list[tuple[str, dict[str, str]]] = []
    seen_deletes: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if request.method == "DELETE":
            seen_deletes.append(path)
            return httpx.Response(204)
        if request.method == "POST":
            body = request.content.decode("latin1")
            fields: dict[str, str] = {}
            for key in ("include_region_meta", "enrich_references", "ocr_mode"):
                marker = f'name="{key}"\r\n\r\n'
                if marker in body:
                    fields[key] = body.split(marker, 1)[1].split("\r\n", 1)[0]
            seen_posts.append((path, fields))
            if path.endswith("/papers/extract"):
                return httpx.Response(200, json={"paper_id": "ok"})
            return httpx.Response(202, json={"job_id": "j-opt", "status": "queued"})
        if path.endswith("/result"):
            return httpx.Response(200, json={"paper_id": "ok"})
        return httpx.Response(200, json={"status": "succeeded"})

    def _routes(fn: object) -> dict[tuple[str, re.Pattern[str]], object]:
        any_url = re.compile(".*")
        return {("GET", any_url): fn, ("POST", any_url): fn, ("DELETE", any_url): fn}

    monkeypatch.setattr(http, "sleep", lambda _s: None)
    with api(routes=_routes(handler)):
        out = bibr_convert.convert_bibr(
            src_dir,
            tmp_path / "out_dir",
            backend="selfhosted",
            api_url="https://bibr.example.org",
            include_region_meta=True,
            enrich_references=False,
            ocr_mode="auto",
        )
    assert isinstance(out, list)
    assert len(out) == 4  # a.html, b.XHTML, c.epub, d.nxml (skip.txt ignored)
    assert all(
        f == {"include_region_meta": "true", "enrich_references": "false", "ocr_mode": "auto"}
        for _, f in seen_posts
    )

    # Defaults omit optional fields
    seen_posts.clear()
    with api(routes=_routes(handler)):
        bibr_convert.convert_bibr(
            src_dir / "a.html",
            tmp_path / "out_default",
            backend="bibr",
            api_url="https://bibr.example.org",
            poll_interval=0.01,
        )
    assert seen_posts == [("/papers/jobs", {})]

    # Timeout issues DELETE /papers/jobs/{job_id}
    def slow_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "DELETE":
            seen_deletes.append(request.url.path)
            return httpx.Response(204)
        if request.method == "POST":
            return httpx.Response(202, json={"job_id": "slow-1", "status": "queued"})
        return httpx.Response(200, json={"status": "running"})

    with api(routes=_routes(slow_handler)):
        with pytest.raises(TimeoutError, match=r"timed out.*cancellation was requested"):
            bibr_convert.convert_bibr(
                src_dir / "a.html",
                tmp_path / "out_timeout",
                backend="bibr",
                api_url="https://bibr.example.org",
                api_key="tok_cancel_1234",
                poll_interval=0.5,
                timeout=0.5,
            )
    assert seen_deletes == ["/papers/jobs/slow-1"]


# -- bibr_corpus R-parity aliases ------------------------------------------------------------


def test_bibr_corpus_r_parity_aliases_roundtrip(tmp_path: Path) -> None:
    p1 = pc.test_paper("First paper text.")
    p1.paper_id = "p1"
    p2 = pc.test_paper("Second paper text.")
    p2.paper_id = "p2"

    # Give minimal 12.0 metadata so paper_to_bibr12 can write v13 JSONL
    p_full = pc.read(
        Path(__file__).resolve().parents[2]
        / "upstream"
        / "metacheck"
        / "tests"
        / "testthat"
        / "fixtures"
        / "bibr12"
        / "v13_full.json"
    )
    jsonl_path = tmp_path / "corpus.jsonl"
    write_bibr_jsonl(p_full, jsonl_path, schema_version="13.0", compress=False)
    assert list_bibr_corpus(jsonl_path) == [p_full.paper_id]
    loaded = read_bibr_corpus(jsonl_path)
    assert loaded.names == [p_full.paper_id]

    # Scalar paper_ids string must not be split into characters; missing values dropped
    loaded_scalar = read_bibr_corpus(jsonl_path, paper_ids=p_full.paper_id)
    assert loaded_scalar.names == [p_full.paper_id]
    loaded_with_na = read_bibr_corpus(jsonl_path, paper_ids=[pd.NA, None, p_full.paper_id])
    assert loaded_with_na.names == [p_full.paper_id]
