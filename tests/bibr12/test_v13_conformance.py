"""Canonical Schema v13.0 conformance, boundary loss, and edge-case roundtrip tests.

Covers the full cross-repo bibr -> pytacheck -> metacheck v13 contract:
1. ``url.where == "furniture"`` (with ``text_id=None, table_id=None``) preserved on read/write
   and surfaced by ``all_urls(scope="with_furniture")``.
2. ``text.kind == "reference"`` without ``section_id`` filtered out by ``text_search()``
   (``include_refs=False``) and body-level checks.
3. ``StatExport`` with null ``start``/``end`` offsets roundtrips cleanly.
4. Populated ``table.html`` with empty ``table.contents=[]`` parses via HTML fallback in
   ``extract_p_values()``, ``stat_p_exact``, and ``_table_tests()``.
5. Multi-level continued tables (``colspan``/``rowspan`` + repeated ``<thead>``) parse cleanly.
6. Unicode minus (``−``) and comparators (``≤``, ``≥``, ``﹤``, ``≪``) in prose and tables.
7. Strict v13.0 write emits explicit ``METACHECK_V13_DROPPED_FIELDS`` warning + runtime warning
   when populated 12.6 fields are omitted, passes ``bibr-export-v13.schema.json`` validation,
   and restores losslessly via ``sidecar=True``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pandas as pd
import pytest

import metacheck as pc
from metacheck.io.bibr12 import read_bibr12, write_bibr12
from metacheck.io.bibr_corpus import read_corpus, write_jsonl_corpus
from metacheck.statout.match_table import _table_tests

V13_SCHEMA_PATH = Path(__file__).parent / "fixtures" / "bibr-export-v13.schema.json"
FULL_126_FIXTURE = (
    Path(__file__).parents[2]
    / "upstream"
    / "metacheck"
    / "tests"
    / "testthat"
    / "fixtures"
    / "bibr12"
    / "full.json"
)


def _v13_validator() -> jsonschema.Draft202012Validator:
    schema = json.loads(V13_SCHEMA_PATH.read_text(encoding="utf-8"))
    return jsonschema.Draft202012Validator(schema)


def _canonical_v13_payload() -> dict[str, Any]:
    """Canonical strict v13.0 payload exercising all 6 cross-repo boundary edge cases."""
    html_continued = (
        "<table><thead>"
        "<tr><th rowspan='2'>Predictor</th><th colspan='3'>Model 1</th></tr>"
        "<tr><th>b</th><th>t</th><th>p-value</th></tr>"
        "</thead><tbody>"
        "<tr><td>Age</td><td>\u22120.42</td><td>\u22122.15</td><td>0.034</td></tr>"
        "</tbody></table>"
        "<table><thead>"
        "<tr><th rowspan='2'>Predictor</th><th colspan='3'>Model 1</th></tr>"
        "<tr><th>b</th><th>t</th><th>p-value</th></tr>"
        "</thead><tbody>"
        "<tr><td>Income</td><td>0.51</td><td>3.80</td><td>\u22640.001</td></tr>"
        "<tr><td>Bonus</td><td>0.12</td><td>1.10</td><td>\ufe640.05\u1d43</td></tr>"
        "</tbody></table>"
    )
    return {
        "paper_id": "v13_conformance_01",
        "schema_version": "13.0",
        "source": {
            "file_name": "v13_conformance_01.pdf",
            "sha256": "a" * 64,
            "input_format": "pdf",
        },
        "metadata": {
            "title": "Schema v13 Conformance Paper",
            "title_formatted": None,
            "abstract": "We test schema v13 edge cases.",
            "abstract_formatted": None,
            "keywords": ["conformance"],
            "doi": "10.1234/v13.conformance.1",
            "pmid": None,
            "pmcid": None,
            "arxiv": None,
            "language": "en",
            "paper_type": "empirical",
            "article_type": "research-article",
            "oecd_l1": None,
            "oecd_l2": None,
            "journal": "Journal of Schema Tests",
            "volume": "1",
            "issue": "2",
            "first_page": "1",
            "last_page": "10",
            "issn": None,
            "publisher": "Test Press",
            "published": "2026",
            "published_date": "2026-12-01",
            "license": "CC-BY-4.0",
            "license_url": "https://creativecommons.org/licenses/by/4.0/",
            "license_spdx": "CC-BY-4.0",
            "funding_statement": None,
            "coi_statement": None,
            "ethics_statement": None,
            "data_availability": "Data at https://osf.io/abcde.",
        },
        "author": [
            {
                "author_id": 1,
                "given": "Ada",
                "family": "Lovelace",
                "suffix": None,
                "literal": None,
                "email": None,
                "corresponding": True,
                "orcid": None,
                "role": [],
                "credit_roles": [],
            }
        ],
        "affiliation": [],
        "funding": [],
        "text": [
            {
                "text_id": 1,
                "text": "The groups differed, t(24) = \u22122.40, p \u2264 .025 and p \u226a .001.",
                "kind": "body",
                "paragraph_id": 1,
                "section_id": 1,
                "page_number": 1,
                "formatted": None,
            },
            {
                "text_id": 2,
                "text": "Table 1. Regression results across continued pages.",
                "kind": "caption",
                "paragraph_id": 2,
                "section_id": None,
                "page_number": 2,
                "formatted": None,
            },
            {
                "text_id": 3,
                "text": "Doe, J. (2021). Unsectioned reference with p = .99 and https://cited.example/ref.",
                "kind": "reference",
                "paragraph_id": 3,
                "section_id": None,
                "page_number": 3,
                "formatted": None,
            },
        ],
        "section": [
            {
                "section_id": 1,
                "header": "Results",
                "level": 1,
                "parent_section_id": None,
                "section_type": "results",
            }
        ],
        "url": [
            {
                "url_id": 1,
                "href": "https://osf.io/abcde",
                "link_text": "OSF",
                "text_id": 1,
                "start": None,
                "end": None,
                "table_id": None,
                "where": "body",
            },
            {
                "url_id": 2,
                "href": "https://publisher.example/terms",
                "link_text": "Terms of Use",
                "text_id": None,
                "start": None,
                "end": None,
                "table_id": None,
                "where": "furniture",
            },
        ],
        "bib": [],
        "bib_author": [],
        "xref": [],
        "figure": [],
        "table": [
            {
                "table_id": 1,
                "label": "1",
                "caption": "Table 1. Regression results across continued pages.",
                "text_id": 2,
                "section_id": 1,
                "page_number": 2,
                "html": html_continued,
                "contents": [],
                "header_rows": 2,
            }
        ],
        "footnote": [],
        "equation": [],
        "stat": [
            {
                "stat_id": 1,
                "text_id": 1,
                "start": None,
                "end": None,
                "grp_id": 1,
                "verbatim": "t(24) = \u22122.40",
                "lhs": "t",
                "df": "24",
                "comp": "=",
                "rhs": "\u22122.40",
            }
        ],
        "supplement": [],
        "subject": [],
        "contributor": [],
        "review": [],
        "review_text": [],
        "metadata_match": [],
        "affiliation_match": [],
        "funding_match": [],
        "bib_match": [],
        "extraction": {
            "producer": {"name": "bibr", "version": "0.13.0", "build_sha": None},
            "converter": None,
            "completed_at": "2026-12-28T00:00:00Z",
            "ocr": None,
            "llm": None,
            "warnings": [],
        },
    }


def test_canonical_v13_payload_validates_against_synced_bibr_schema() -> None:
    validator = _v13_validator()
    payload = _canonical_v13_payload()
    errors = list(validator.iter_errors(payload))
    assert errors == [], [e.message for e in errors]


def test_v13_roundtrip_preserves_furniture_null_offsets_ref_filter_and_html_tables(
    tmp_path: Path,
) -> None:
    src = tmp_path / "canonical_v13.json"
    src.write_text(json.dumps(_canonical_v13_payload()), encoding="utf-8")

    paper = read_bibr12(src)

    # 1. url.where == "furniture" preserved and surfaced under scope="with_furniture"
    assert paper.url["where"].tolist() == ["body", "furniture"]
    urls_main = pc.module_run(paper, "all_urls", scope="main")
    assert urls_main.table["url"].tolist() == ["https://osf.io/abcde"]
    urls_furn = pc.module_run(paper, "all_urls", scope="with_furniture")
    assert urls_furn.table["url"].tolist() == [
        "https://osf.io/abcde",
        "https://publisher.example/terms",
    ]

    # 2. text.kind == "reference" without section_id excluded from text_search() by default
    body_rows = pc.text_search(paper)
    assert body_rows.loc[body_rows["place"] != "table_cell", "text_id"].tolist() == [1, 2]
    all_rows = pc.text_search(paper, include_refs=True, tables=False)
    assert all_rows["text_id"].tolist() == [1, 2, 3]

    # 3. StatExport with null offsets preserved
    assert len(paper.stat) == 1
    assert pd.isna(paper.stat["start"].iloc[0])
    assert pd.isna(paper.stat["end"].iloc[0])

    # 4 & 5 & 6. Populated table.html + empty contents + multi-level continued headers + Unicode
    pvals = pc.extract_p_values(paper)
    # 2 in body (p <= .025, p << .001) + 3 in continued HTML table (0.034, <=0.001, <0.05)
    # and NOT p = .99 from the unsectioned reference row!
    assert len(pvals) == 5
    assert pvals["p_value"].tolist() == pytest.approx([0.025, 0.001, 0.034, 0.001, 0.05])
    assert pvals["place"].tolist() == ["body", "body", "table_cell", "table_cell", "table_cell"]

    spe = pc.module_run(paper, "stat_p_exact")
    assert len(spe.table) == 5
    assert spe.traffic_light != "na"

    table_tests = _table_tests(paper)
    assert len(table_tests) == 3
    fams = {c["family"] for c in table_tests[0]["components"]}
    assert {"b", "t", "p"} <= fams

    # Roundtrip write back to strict v13.0 and validate against canonical bibr v13 schema
    dst = tmp_path / "roundtrip_v13.json"
    write_bibr12(paper, dst, target_version="13.0")
    written = json.loads(dst.read_text(encoding="utf-8"))
    errors = list(_v13_validator().iter_errors(written))
    assert errors == [], [e.message for e in errors]

    reread = read_bibr12(dst)
    assert reread.url["where"].tolist() == ["body", "furniture"]
    assert pd.isna(reread.stat["start"].iloc[0])
    assert pc.text_search(reread, tables=False)["text_id"].tolist() == [1, 2]


def test_strict_v13_write_warns_on_dropped_126_fields_and_lossless_sidecar(
    tmp_path: Path,
) -> None:
    paper = read_bibr12(FULL_126_FIXTURE)
    # Mark as converted 12.6 with populated 12.6 fields across metadata, tables, and related
    paper.info["schema_version"] = "12.6"
    paper["extraction"]["producer"] = {
        "name": "metacheck-jats",
        "version": "0.6.1",
        "build_sha": None,
    }
    paper.info["copyright_holder"] = "Test Authors"
    paper.info["word_count"] = 5100
    paper.info["ai_statement"] = "No AI tools were used."
    paper["funding"] = pd.DataFrame(
        {
            "funding_id": pd.array([1], dtype="Int64"),
            "funder": pd.array(["NWO"], dtype="string"),
            "award_ids": [["VI.Vidi.999"]],
            "funder_doi": pd.array(["10.13039/501100003246"], dtype="string"),
            "recipients": [["A. Lovelace"]],
        }
    )
    paper["bib"] = pd.DataFrame(
        {
            "bib_id": pd.array([1], dtype="Int64"),
            "text_id": pd.array([pd.NA], dtype="Int64"),
            "bib_type": pd.array(["dataset"], dtype="string"),
            "doi": pd.array(["10.5281/zenodo.1"], dtype="string"),
            "title": pd.array(["Dataset"], dtype="string"),
            "authors": pd.array(["Lovelace, A."], dtype="string"),
            "relation": pd.array(["isSupplementTo"], dtype="string"),
        }
    )
    paper["figure"] = pd.DataFrame(
        {
            "figure_id": pd.array([1], dtype="Int64"),
            "label": pd.array(["1"], dtype="string"),
            "caption": pd.array(["Figure 1."], dtype="string"),
            "alt_text": pd.array(["Bar chart of group means"], dtype="string"),
            "image_file": pd.array(["fig1.png"], dtype="string"),
        }
    )
    paper["related"] = pd.DataFrame(
        {
            "related_id": pd.array([1], dtype="Int64"),
            "relation": pd.array(["preprint"], dtype="string"),
            "doi": pd.array(["10.31234/osf.io/abcde"], dtype="string"),
            "url": pd.array(["https://osf.io/abcde"], dtype="string"),
            "title": pd.array(["Preprint"], dtype="string"),
        }
    )

    with pytest.warns(UserWarning, match="Strict bibr 13.0 export omitted populated 12.6 field"):
        out_path = pc.paper_write(paper, "strict_13", tmp_path, schema_version="13.0", sidecar=True)
    assert isinstance(out_path, Path)

    raw = json.loads(out_path.read_text(encoding="utf-8"))
    # Strict v13.0 JSON stays 100% valid against bibr-export-v13.schema.json
    errors = list(_v13_validator().iter_errors(raw))
    assert errors == [], [e.message for e in errors]
    assert "related" not in raw
    assert "copyright_holder" not in raw["metadata"]
    assert "recipients" not in raw["funding"][0]
    assert "relation" not in raw["bib"][0]
    assert "alt_text" not in raw["figure"][0]

    # Explicit warning recorded in extraction.warnings
    warn_codes = [w.get("code") for w in raw["extraction"]["warnings"] if isinstance(w, dict)]
    assert "METACHECK_V13_DROPPED_FIELDS" in warn_codes

    # Sidecar written and automatically restored on read_bibr12()
    sidecar_path = tmp_path / "strict_13.v126-extras.json"
    assert sidecar_path.is_file()
    reread = read_bibr12(out_path)
    assert reread.info["copyright_holder"].iloc[0] == "Test Authors"
    assert int(reread.info["word_count"].iloc[0]) == 5100
    assert reread.info["ai_statement"].iloc[0] == "No AI tools were used."
    assert list(reread.funding["recipients"].iloc[0]) == ["A. Lovelace"]
    assert reread.bib["relation"].iloc[0] == "isSupplementTo"
    assert reread.figure["alt_text"].iloc[0] == "Bar chart of group means"
    assert reread.figure["image_file"].iloc[0] == "fig1.png"
    assert len(reread["related"]) == 1
    assert reread["related"]["doi"].iloc[0] == "10.31234/osf.io/abcde"

    # Also verify write_jsonl_corpus(..., sidecar=True)
    jsonl_path = tmp_path / "corpus.jsonl"
    with pytest.warns(UserWarning, match="Strict bibr 13.0 export omitted populated 12.6 field"):
        write_jsonl_corpus(paper, jsonl_path, schema_version="13.0", compress=False, sidecar=True)
    assert Path(f"{jsonl_path}.v126-extras.json").is_file()
    reloaded = read_corpus(jsonl_path)
    assert len(reloaded) == 1


def test_v13_supplement_repo_url_detected_without_duplicating_url_table() -> None:
    p = pc.test_paper(["We ran an experiment with 50 participants."])
    info = p.info.copy()
    info["doi"] = pd.array(["10.1234/v13.supp.1"], dtype="string")
    info["data_availability"] = pd.array(
        ["All boundary fixtures and code are archived at https://osf.io/abcde."],
        dtype="string",
    )
    p.info = info
    p["url"] = pd.DataFrame(
        {
            "url_id": pd.array([1], dtype="Int64"),
            "href": pd.array(["https://osf.io/abcde"], dtype="string"),
            "link_text": pd.array([pd.NA], dtype="string"),
            "text_id": pd.array([1], dtype="Int64"),
            "start": pd.array([pd.NA], dtype="Int64"),
            "end": pd.array([pd.NA], dtype="Int64"),
            "table_id": pd.array([pd.NA], dtype="Int64"),
            "where": pd.array(["body"], dtype="string"),
        }
    )
    p["supplement"] = pd.DataFrame(
        {
            "supplement_id": pd.array([1], dtype="Int64"),
            "label": pd.array(["Supplementary Data 1"], dtype="string"),
            "text_id": pd.array([pd.NA], dtype="Int64"),
            "caption": pd.array(["Boundary test bundle."], dtype="string"),
            "doi": pd.array(["10.17605/osf.io/abcde"], dtype="string"),
            "url": pd.array(["https://osf.io/abcde"], dtype="string"),
            "file_name": pd.array(["boundary_cases.csv"], dtype="string"),
            "media_type": pd.array(["text/csv"], dtype="string"),
        }
    )

    # Does not duplicate url[] entry in osf_links()
    links = pc.osf_links(p)
    assert links["href"].tolist() == ["https://osf.io/abcde"]

    # open_practices surfaces data_open via supplement[].url
    mo = pc.module_run(p, "open_practices")
    assert bool(mo.summary_table["data_open"].iloc[0])
    assert mo.summary_table["data_sharing"].iloc[0] == "repository"
    assert any("https://osf.io/abcde" in x for x in mo.report)

    # When url[] is empty and link appears ONLY in supplement[].url, both detect it
    p_only = p.copy()
    p_only["url"] = p["url"].iloc[:0]
    info_only = p_only.info.copy()
    info_only["data_availability"] = pd.array([pd.NA], dtype="string")
    p_only.info = info_only
    assert pc.osf_links(p_only)["href"].tolist() == ["https://osf.io/abcde"]
    mo_only = pc.module_run(p_only, "open_practices")
    assert bool(mo_only.summary_table["data_open"].iloc[0])
    assert mo_only.summary_table["data_sharing"].iloc[0] == "repository"
